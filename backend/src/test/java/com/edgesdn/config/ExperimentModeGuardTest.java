package com.edgesdn.config;

import com.edgesdn.audit.AuditService;
import com.edgesdn.audit.AuditType;
import com.edgesdn.common.Exceptions.ForbiddenException;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;

class ExperimentModeGuardTest {

    @Test
    void disabledByDefaultRejectsWithForbiddenWithoutAudit() {
        EdgeProperties properties = new EdgeProperties();
        AuditService audit = mock(AuditService.class);
        ExperimentModeGuard guard = new ExperimentModeGuard(properties, audit);

        assertThrows(ForbiddenException.class,
                () -> guard.requireEnabled("RQ3_CLOSED_LOOP", "admin"));
        verify(audit, never()).record(any(), any(), any(), any(), any(), any());
    }

    @Test
    void enabledModeWritesAuditEvent() {
        EdgeProperties properties = new EdgeProperties();
        properties.setExperimentMode(true);
        AuditService audit = mock(AuditService.class);
        ExperimentModeGuard guard = new ExperimentModeGuard(properties, audit);

        guard.requireEnabled("RQ3_CLOSED_LOOP", "admin");

        verify(audit).record(eq(AuditType.EXPERIMENT_MODE_ENABLED), eq("admin"),
                eq(null), eq(null), eq("Experiment mode enabled for RQ3_CLOSED_LOOP"), any());
    }
}
