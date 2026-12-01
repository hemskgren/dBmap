"""Additive compatibility changes for existing device-monitor tables.

These keep historical rows. They do not create a second database.
"""

from sqlalchemy import inspect, text


def migrate_checkpoint_diagnostics(engine) -> None:
    """Add the single diagnostics column. Existing checkpoint rows stay in place."""
    if "device_monitor_checkpoints" not in inspect(engine).get_table_names():
        return
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("device_monitor_checkpoints")
    }
    if "diagnostics" in columns:
        return
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE device_monitor_checkpoints ADD COLUMN diagnostics TEXT")
        )


def migrate_gap_watermark(engine) -> None:
    """Add the gap watermark. Existing checkpoint and sample rows stay in place."""
    if "device_monitor_checkpoints" not in inspect(engine).get_table_names():
        return
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("device_monitor_checkpoints")
    }
    if "gaps_reliable_after" in columns:
        return
    with engine.begin() as connection:
        connection.execute(
            text(
                "ALTER TABLE device_monitor_checkpoints "
                "ADD COLUMN gaps_reliable_after VARCHAR(40)"
            )
        )


def migrate_excluded_state(engine) -> None:
    """Allow the excluded availability state without rewriting sample rows.

    SQLite cannot change a CHECK constraint in place. Existing databases get a
    same-shaped replacement table; retained rows are copied unchanged.
    """
    if engine.dialect.name != "sqlite":
        return
    with engine.connect() as connection:
        sql = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type = 'table' "
            "AND name = 'device_monitor_samples'"
        ).scalar()
        if not sql or "excluded" in sql:
            return
        foreign_keys = connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.commit()
        try:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            connection.exec_driver_sql(
                "DROP TABLE IF EXISTS device_monitor_samples_excluded"
            )
            connection.exec_driver_sql(
                """
                CREATE TABLE device_monitor_samples_excluded (
                    sample_id VARCHAR(36) NOT NULL PRIMARY KEY,
                    hub_id VARCHAR(64) NOT NULL,
                    node_id VARCHAR(64) NOT NULL,
                    observed_at DATETIME NOT NULL,
                    overall_availability VARCHAR(16) NOT NULL,
                    overall_health VARCHAR(16) NOT NULL,
                    source VARCHAR(32) NOT NULL,
                    CONSTRAINT ck_device_monitor_samples_availability CHECK (
                        overall_availability IN (
                            'available', 'degraded', 'unavailable', 'unobserved', 'excluded'
                        )
                    ),
                    CONSTRAINT ck_device_monitor_samples_health CHECK (
                        overall_health IN ('healthy', 'degraded', 'unhealthy', 'unknown')
                    )
                )
                """
            )
            connection.exec_driver_sql(
                "INSERT INTO device_monitor_samples_excluded "
                "(sample_id, hub_id, node_id, observed_at, overall_availability, "
                "overall_health, source) "
                "SELECT sample_id, hub_id, node_id, observed_at, overall_availability, "
                "overall_health, source FROM device_monitor_samples"
            )
            connection.exec_driver_sql("DROP TABLE device_monitor_samples")
            connection.exec_driver_sql(
                "ALTER TABLE device_monitor_samples_excluded "
                "RENAME TO device_monitor_samples"
            )
            connection.exec_driver_sql(
                "CREATE INDEX ix_device_monitor_samples_hub_id "
                "ON device_monitor_samples (hub_id)"
            )
            connection.exec_driver_sql(
                "CREATE INDEX ix_device_monitor_samples_node_id "
                "ON device_monitor_samples (node_id)"
            )
            connection.exec_driver_sql(
                "CREATE INDEX ix_device_monitor_samples_observed_at "
                "ON device_monitor_samples (observed_at)"
            )
            connection.exec_driver_sql(
                "CREATE INDEX ix_device_monitor_samples_node_observed "
                "ON device_monitor_samples (node_id, observed_at)"
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.exec_driver_sql(f"PRAGMA foreign_keys={foreign_keys}")
