package com.edgesdn.config;

import com.edgesdn.audit.AuditService;
import com.edgesdn.audit.AuditType;
import com.edgesdn.common.Exceptions.ConflictException;
import org.springframework.stereotype.Component;

import java.util.Map;

/** Guard for additive experiment-only workflows; disabled by default. */
@Component
public class ExperimentModeGuard {
    private final EdgeProperties properties;
    private final AuditService audit;

    public ExperimentModeGuard(EdgeProperties properties, AuditService audit) {
        this.properties = properties;
        this.audit = audit;
    }

    public void requireEnabled(String mode, String actor) {
        if (!properties.isExperimentMode()) {
            throw new ConflictException("Experiment mode is disabled; set EDGE_EXPERIMENT_MODE=true to enable " + mode);
        }
        audit.record(AuditType.EXPERIMENT_MODE_ENABLED, actor, null, null,
                "Experiment mode enabled for " + mode, Map.of("mode", mode));
    }
}
