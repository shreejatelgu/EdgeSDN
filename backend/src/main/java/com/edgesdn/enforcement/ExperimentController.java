package com.edgesdn.enforcement;

import com.edgesdn.config.EdgeProperties;
import com.edgesdn.config.ExperimentModeGuard;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

import java.security.Principal;
import java.util.Map;

/** ADMIN-only experiment exports; application behavior remains disabled unless explicitly enabled. */
@RestController
public class ExperimentController {
    private final EdgeProperties properties;
    private final ExperimentModeGuard guard;
    private final TwinVsLiveExportService export;

    public ExperimentController(EdgeProperties properties, ExperimentModeGuard guard,
                                TwinVsLiveExportService export) {
        this.properties = properties;
        this.guard = guard;
        this.export = export;
    }

    @GetMapping("/api/experiments/status")
    public Map<String, Object> status(Principal principal) {
        guard.requireEnabled("RQ2_TWIN_FIDELITY_PREFLIGHT", principal.getName());
        return Map.of("experimentMode", properties.isExperimentMode(), "role", "ADMIN");
    }

    @GetMapping(value = "/api/experiments/twin-vs-live.csv", produces = "text/csv")
    public ResponseEntity<String> twinVsLive(Principal principal) {
        guard.requireEnabled("RQ2_TWIN_VS_LIVE_EXPORT", principal.getName());
        return ResponseEntity.ok()
                .contentType(new MediaType("text", "csv"))
                .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename=twin-vs-live.csv")
                .body(export.csv());
    }

}
