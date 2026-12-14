"""Check effective PostgreSQL grants from verified candidate packages in a disposable lab."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from disposable_postgres import disposable_postgres
from package_candidates import (MANIFEST, REVISION, ROOT, SYNAPSE_MIGRATIONS, check_package, checksum,
                                package_manifest)


SCHEMAS = {"ackcident": "priv/lab.sql", "synapse": "priv/submissions.sql"}
ACK_TABLES = ("profile", "deliveries", "claims", "effects", "attempt_audit")
TABLE_GRANTS = {
    "ackcident_observer": {f"ackcident_lab.{table}": ["SELECT"] for table in ACK_TABLES},
    "ackcident_worker": {
        f"ackcident_lab.{table}": ["SELECT"] if table == "profile" else ["INSERT", "SELECT"]
        for table in ACK_TABLES
    },
    "synapse_worker": {
        "public.synapse_runs": ["INSERT", "SELECT", "UPDATE"],
        "public.synapse_tasks": ["INSERT", "SELECT", "UPDATE"],
        "public.synapse_events": ["INSERT", "SELECT"],
        "public.synapse_dispatches": ["INSERT", "SELECT", "UPDATE"],
        "public.synapse_synthetic_effects": ["INSERT", "SELECT"],
    },
}
COLUMN_GRANTS = {"ackcident_worker": [
    ["ackcident_lab.deliveries", "acknowledged", "UPDATE"],
    ["ackcident_lab.deliveries", "attempts", "UPDATE"],
]}

# The inquiry functions resolve table, column, inherited and PUBLIC grants.
ACCESS = """
WITH relations AS (
    SELECT c.oid, c.relowner, n.nspname || '.' || c.relname AS name
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('ackcident_lab', 'public') AND c.relkind IN ('r', 'p')
), permissions(privilege) AS (
    VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'),
           ('REFERENCES'), ('TRIGGER'), ('MAINTAIN')
), columns AS (
    SELECT t.oid, t.name, a.attname, a.attnum, p.privilege
    FROM relations t JOIN pg_attribute a ON a.attrelid = t.oid
    CROSS JOIN permissions p
    WHERE a.attnum > 0 AND NOT a.attisdropped
      AND p.privilege IN ('SELECT', 'INSERT', 'UPDATE', 'REFERENCES')
)
SELECT jsonb_build_object(
    'login', r.rolcanlogin,
    'administrative_role', r.rolsuper OR r.rolcreaterole OR r.rolcreatedb
        OR r.rolreplication OR r.rolbypassrls,
    'database_create', has_database_privilege(r.oid, current_database(), 'CREATE'),
    'ackcident_lab_usage', has_schema_privilege(r.oid, 'ackcident_lab', 'USAGE'),
    'schema_create', ARRAY(SELECT nspname FROM pg_namespace
                           WHERE has_schema_privilege(r.oid, oid, 'CREATE') ORDER BY nspname),
    'member_of', ARRAY(SELECT parent.rolname FROM pg_auth_members m
                       JOIN pg_roles parent ON parent.oid = m.roleid
                       WHERE m.member = r.oid ORDER BY parent.rolname),
    'owned_tables', ARRAY(SELECT name FROM relations WHERE relowner = r.oid ORDER BY name),
    'can_grant', EXISTS (
        SELECT 1 FROM relations t CROSS JOIN permissions p
        WHERE has_table_privilege(r.oid, t.oid, p.privilege || ' WITH GRANT OPTION')
    ) OR EXISTS (
        SELECT 1 FROM columns c
        WHERE has_column_privilege(r.oid, c.oid, c.attnum, c.privilege || ' WITH GRANT OPTION')
    ),
    'tables', COALESCE((
        SELECT jsonb_object_agg(name, grants) FROM (
            SELECT t.name, array_agg(p.privilege ORDER BY p.privilege) AS grants
            FROM relations t CROSS JOIN permissions p
            WHERE has_table_privilege(r.oid, t.oid, p.privilege)
            GROUP BY t.name
        ) AS table_grants
    ), '{}'::jsonb),
    'columns', ARRAY(
        SELECT ARRAY[c.name, c.attname::text, c.privilege] FROM columns c
        WHERE has_column_privilege(r.oid, c.oid, c.attnum, c.privilege)
          AND NOT has_table_privilege(r.oid, c.oid, c.privilege)
        ORDER BY c.name, c.attname, c.privilege
    )
)
FROM pg_roles r WHERE r.rolname = :'role';
"""


def audit(ackcident_schema, synapse_schemas):
    roles = {}
    with disposable_postgres() as cluster:
        cluster.sql(ackcident_schema)
        for schema in synapse_schemas:
            cluster.sql(schema)
        postgresql = cluster.sql("SHOW server_version;", read_only=True)
        socket_only = cluster.sql("SHOW listen_addresses;", read_only=True) == ""
        for role, tables in TABLE_GRANTS.items():
            actual = json.loads(cluster.sql(ACCESS, variables=(("role", role),), read_only=True))
            expected = {"login": True, "administrative_role": False, "database_create": False,
                        "ackcident_lab_usage": role.startswith("ackcident_"),
                        "schema_create": [], "member_of": [], "owned_tables": [], "can_grant": False,
                        "tables": tables, "columns": COLUMN_GRANTS.get(role, [])}
            roles[role] = {"expected": expected, "observed": actual, "passed": actual == expected}
    return {"roles": roles, "postgresql": postgresql, "socket_only": socket_only,
            "passed": socket_only and all(role["passed"] for role in roles.values())}


def main(packages, output, synapse_baseline=None):
    manifest = package_manifest(packages)
    report = {"source_commit": manifest["source_commit"], "manifest_sha256": checksum(packages / MANIFEST),
              "packages": {}, "roles": {}}
    with TemporaryDirectory(prefix="alchemy-role-audit-") as directory:
        staging = Path(directory)
        for product, schema in SCHEMAS.items():
            check_package(packages, manifest, product, staging / product)
            package = manifest["packages"][product]
            report["packages"][product] = {"archive_sha256": package["sha256"],
                                            "schema_sha256": package["members"][schema]["sha256"]}
        ackcident_schema = (staging / "ackcident" / SCHEMAS["ackcident"]).read_text(encoding="utf8")
        synapse_schema = (staging / "synapse" / SCHEMAS["synapse"]).read_text(encoding="utf8")
        report.update(audit(ackcident_schema, [synapse_schema]))
        if synapse_baseline is not None:
            source = subprocess.check_output(
                ["git", "show", f"{synapse_baseline}:elixir/synapse/{SCHEMAS['synapse']}"], cwd=ROOT, timeout=15,
            )
            migrations = {name: (staging / "synapse/priv" / name).read_bytes() for name in SYNAPSE_MIGRATIONS}
            upgrade = audit(ackcident_schema, [source.decode(), *(body.decode() for body in migrations.values())])
            report["synapse_upgrade"] = {
                "baseline_commit": synapse_baseline, "baseline_schema_sha256": sha256(source).hexdigest(),
                "migration_sha256": {name: sha256(body).hexdigest() for name, body in migrations.items()}, **upgrade,
            }
            report["passed"] = report["passed"] and upgrade["passed"]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    if not report["passed"]:
        raise SystemExit(f"Database privileges differ from the expected policy. See {output}")
    print("Verified the packaged ACKcident observer and worker grants and the Synapse worker grants")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packages", type=Path, help="directory of the attested candidate archives")
    parser.add_argument("--synapse-baseline", help="full frozen beta commit to audit after applying the migrations")
    parser.add_argument("--output", type=Path, default=Path("dist/m5-database-roles.json"))
    args = parser.parse_args()
    if args.synapse_baseline is not None and not REVISION.fullmatch(args.synapse_baseline):
        parser.error("--synapse-baseline requires a full source commit")
    main(args.packages, args.output, args.synapse_baseline)
