package com.edgesdn.recommendation;

import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.sql.DatabaseMetaData;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.Statement;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class RecommendationSchemaMigrationTest {

    @Test
    void migrationAddsReplayCountAndWorkloadColumnsWithoutChangingExistingRows() throws Exception {
        String database = "recommendation_migration_" + UUID.randomUUID().toString().replace("-", "");
        String url = "jdbc:h2:mem:" + database
                + ";MODE=PostgreSQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1";
        try (Connection connection = DriverManager.getConnection(url, "sa", "");
             Statement statement = connection.createStatement()) {
            statement.execute("""
                    CREATE TABLE recommendation (
                        id BIGINT PRIMARY KEY,
                        status VARCHAR(30) NOT NULL,
                workload_protocol VARCHAR(8),
                predicted_utilization DOUBLE PRECISION NOT NULL,
                congestion_risk DOUBLE PRECISION NOT NULL,
                confidence DOUBLE PRECISION NOT NULL
                    )
                    """);
            statement.execute("""
                    CREATE TABLE recommendation_candidate (
                        id BIGINT PRIMARY KEY,
                recommendation_id BIGINT NOT NULL,
                confidence DOUBLE PRECISION NOT NULL
                    )
                    """);
            statement.execute("INSERT INTO recommendation (id, status, workload_protocol, predicted_utilization, "
            + "congestion_risk, confidence) VALUES (7, 'REVERTED', 'TCP', 0.8, 0.7, 0.9)");
            statement.execute("INSERT INTO recommendation_candidate (id, recommendation_id, confidence) "
            + "VALUES (9, 7, 0.9)");
        }

        Flyway flyway = Flyway.configure()
                .dataSource(url, "sa", "")
                .locations("classpath:db/migration")
                .baselineOnMigrate(true)
                .baselineVersion("0")
                .load();
        flyway.migrate();
        flyway.migrate();

        try (Connection connection = DriverManager.getConnection(url, "sa", "");
             Statement statement = connection.createStatement();
             ResultSet row = statement.executeQuery("""
                     SELECT status, workload_protocol, workload_parallel_streams,
                            workload_window_size, experiment_replay_count
                     FROM recommendation WHERE id = 7
                     """)) {
            assertTrue(row.next());
            assertEquals("REVERTED", row.getString("status"));
            assertEquals("TCP", row.getString("workload_protocol"));
            assertNull(row.getObject("workload_parallel_streams"));
            assertNull(row.getObject("workload_window_size"));
            assertEquals(0, row.getInt("experiment_replay_count"));
            assertFalse(row.next());
        }

        try (Connection connection = DriverManager.getConnection(url, "sa", "");
             ResultSet column = connection.getMetaData().getColumns(null, "public", "recommendation",
                     "experiment_replay_count")) {
            assertTrue(column.next());
            assertEquals("INTEGER", column.getString("TYPE_NAME"));
            assertEquals(DatabaseMetaData.columnNoNulls, column.getInt("NULLABLE"));
            assertEquals("0", column.getString("COLUMN_DEF"));
        }
        assertColumn(url, "recommendation", "workload_parallel_streams", "INTEGER",
                DatabaseMetaData.columnNullable, 0);
        assertColumn(url, "recommendation", "workload_window_size", "CHARACTER VARYING",
                DatabaseMetaData.columnNullable, 8);
        assertColumn(url, "recommendation", "control_mode", "CHARACTER VARYING",
                DatabaseMetaData.columnNullable, 40);
        assertColumn(url, "recommendation", "measured_utilization", "DOUBLE PRECISION",
                DatabaseMetaData.columnNullable, 0);
        assertColumn(url, "recommendation", "predicted_utilization", "DOUBLE PRECISION",
                DatabaseMetaData.columnNullable, 0);
        assertColumn(url, "recommendation", "congestion_risk", "DOUBLE PRECISION",
                DatabaseMetaData.columnNullable, 0);
        assertColumn(url, "recommendation", "confidence", "DOUBLE PRECISION",
                DatabaseMetaData.columnNullable, 0);
        assertColumn(url, "recommendation_candidate", "simulated", "BOOLEAN",
                DatabaseMetaData.columnNoNulls, 1);
        assertColumn(url, "recommendation_candidate", "confidence", "DOUBLE PRECISION",
                DatabaseMetaData.columnNullable, 0);
        try (Connection connection = DriverManager.getConnection(url, "sa", "");
             Statement statement = connection.createStatement();
             ResultSet candidate = statement.executeQuery("SELECT simulated FROM recommendation_candidate WHERE id = 9")) {
            assertTrue(candidate.next());
            assertTrue(candidate.getBoolean("simulated"));
            assertFalse(candidate.next());
        }
    }

    private void assertColumn(String url, String table, String name, String expectedType, int expectedNullability,
                              int expectedSize) throws Exception {
        try (Connection connection = DriverManager.getConnection(url, "sa", "");
             ResultSet column = connection.getMetaData().getColumns(null, "public", table, name)) {
            assertTrue(column.next());
            assertEquals(expectedType, column.getString("TYPE_NAME"));
            assertEquals(expectedNullability, column.getInt("NULLABLE"));
            if (expectedSize > 0) {
                assertEquals(expectedSize, column.getInt("COLUMN_SIZE"));
            }
        }
    }
}
