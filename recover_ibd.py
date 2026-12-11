"""One-off recovery: import orphaned .ibd files from `myshop` into `myshop_new`.

Old ibdata1 was lost, so InnoDB's dictionary forgot every table. The .ibd
files on disk still hold the data. We rebuilt an identical schema via Django
migrations in `myshop_new`; for each table we:
  1. drop its FK constraints, then its secondary indexes
     (MariaDB requires a PK-only target for .cfg-less IMPORT TABLESPACE)
  2. DISCARD the empty tablespace, copy the old .ibd in, IMPORT it
  3. re-add the dropped indexes and FK constraints

Original .ibd files are copied, never moved/deleted.
"""
import os
import re
import shutil
import sys
import time

import pymysql

DATA = r"C:\xampp\mysql\data"
SRC_DB = "myshop"
DST_DB = "myshop_new"
SRC_DIR = os.path.join(DATA, SRC_DB)
DST_DIR = os.path.join(DATA, DST_DB)

conn = pymysql.connect(host="127.0.0.1", user="root", database=DST_DB,
                       autocommit=True)
cur = conn.cursor()


def parse_create_table(ddl):
    """Return (fk_clauses, index_clauses) as re-addable ALTER fragments."""
    fks, idxs = [], []
    for raw in ddl.splitlines():
        line = raw.strip().rstrip(",")
        if not line:
            continue
        if line.startswith("CONSTRAINT"):
            fks.append(line)
        elif re.match(r"^(UNIQUE |FULLTEXT |SPATIAL )?KEY ", line):
            if line.startswith("UNIQUE KEY"):
                idxs.append("UNIQUE INDEX " + line[len("UNIQUE KEY "):])
            elif line.startswith("FULLTEXT KEY"):
                idxs.append("FULLTEXT INDEX " + line[len("FULLTEXT KEY "):])
            elif line.startswith("SPATIAL KEY"):
                idxs.append("SPATIAL INDEX " + line[len("SPATIAL KEY "):])
            else:
                idxs.append("INDEX " + line[len("KEY "):])
    return fks, idxs


def names_from(clause):
    return re.match(r"^(?:CONSTRAINT `([^`]+)`|(?:UNIQUE |FULLTEXT |SPATIAL )?INDEX `([^`]+)`)",
                    clause)


cur.execute("SET FOREIGN_KEY_CHECKS=0")
cur.execute(
    "SELECT table_name FROM information_schema.tables "
    "WHERE table_schema=%s ORDER BY table_name", (SRC_DB,))
tables = [r[0] for r in cur.fetchall()]

done_path = "/tmp/recover_done.txt"
done = set()
if os.path.exists(done_path):
    with open(done_path) as f:
        done = {l.strip() for l in f if l.strip()}
done_file = open(done_path, "a")

# pass 1: capture defs, drop FKs + secondary indexes
defs = {}
for t in tables:
    if t in done:
        continue
    cur.execute(f"SHOW CREATE TABLE `{DST_DB}`.`{t}`")
    fks, idxs = parse_create_table(cur.fetchone()[1])
    defs[t] = (fks, idxs)
    for fk in fks:
        name = re.match(r"CONSTRAINT `([^`]+)`", fk).group(1)
        cur.execute(f"ALTER TABLE `{t}` DROP FOREIGN KEY `{name}`")
    for idx in idxs:
        name = re.match(r"(?:UNIQUE |FULLTEXT |SPATIAL )?INDEX `([^`]+)`",
                        idx).group(1)
        cur.execute(f"ALTER TABLE `{t}` DROP INDEX `{name}`")
print("pass1 done", flush=True)

# pass 2: discard / copy / import
failed = []
for t in tables:
    if t in done:
        continue
    try:
        cur.execute(f"ALTER TABLE `{t}` DISCARD TABLESPACE")
        shutil.copy2(os.path.join(SRC_DIR, t + ".ibd"),
                     os.path.join(DST_DIR, t + ".ibd"))
        cur.execute(f"ALTER TABLE `{t}` IMPORT TABLESPACE")
    except Exception as e:  # noqa: BLE001
        failed.append((t, str(e)))
        print(f"FAIL {t}: {e}", flush=True)
        continue
    done_file.write(t + "\n")
    done_file.flush()
print("pass2 done", flush=True)

# pass 3: re-add indexes and FKs (all FKs last so parent indexes exist)
for t, (fks, idxs) in defs.items():
    for idx in idxs:
        cur.execute(f"ALTER TABLE `{t}` ADD {idx}")
for t, (fks, idxs) in defs.items():
    for fk in fks:
        cur.execute(f"ALTER TABLE `{t}` ADD {fk}")
print("pass3 done", flush=True)

print(f"FAILED TABLES: {len(failed)}")
for t, e in failed:
    print(" -", t, "=>", e)
done_file.close()
