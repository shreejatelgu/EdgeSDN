package com.edgesdn.enforcement;

import com.edgesdn.config.EdgeProperties;
import com.edgesdn.config.ExperimentModeGuard;
import com.edgesdn.recommendation.Recommendation;
import com.edgesdn.recommendation.RecommendationService;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RestController;

import java.security.Principal;
import java.util.Map;

/** ADMIN-only experiment exports; application behavior remains disabled unless explicitly enabled. */
@RestController
public class ExperimentController {
    private final EdgeProperties properties;
    private final ExperimentModeGuard guard;
    private final TwinVsLiveExportService export;
    private final RecommendationService recommendations;

    public ExperimentController(EdgeProperties properties, ExperimentModeGuard guard,
                                TwinVsLiveExportService export, RecommendationService recommendations) {
        this.properties = properties;
        this.guard = guard;
        this.export = export;
        this.recommendations = recommendations;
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

    @PostMapping("/api/experiments/recommendations/{id}/rearm")
    public Recommendation rearmForCandidateReplay(@PathVariable long id, Principal principal) {
        guard.requireEnabled("RQ2_CANDIDATE_RANK_REPLAY", principal.getName());
        return recommendations.rearmForCandidateReplay(id, principal.getName());
    }

}
