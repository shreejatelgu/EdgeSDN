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
                        workload_protocol VARCHAR(8)
                    )
                    """);
            statement.execute("INSERT INTO recommendation (id, status, workload_protocol) "
                    + "VALUES (7, 'REVERTED', 'TCP')");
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
        assertColumn(url, "workload_parallel_streams", "INTEGER", DatabaseMetaData.columnNullable, 0);
        assertColumn(url, "workload_window_size", "CHARACTER VARYING", DatabaseMetaData.columnNullable, 8);
    }

    private void assertColumn(String url, String name, String expectedType, int expectedNullability,
                              int expectedSize) throws Exception {
        try (Connection connection = DriverManager.getConnection(url, "sa", "");
             ResultSet column = connection.getMetaData().getColumns(null, "public", "recommendation", name)) {
            assertTrue(column.next());
            assertEquals(expectedType, column.getString("TYPE_NAME"));
            assertEquals(expectedNullability, column.getInt("NULLABLE"));
            if (expectedSize > 0) {
                assertEquals(expectedSize, column.getInt("COLUMN_SIZE"));
            }
        }
    }
}
