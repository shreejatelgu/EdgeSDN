package com.edgesdn.enforcement;

import com.edgesdn.config.EdgeProperties;
import com.edgesdn.config.ExperimentControlMode;
import com.edgesdn.config.ExperimentControlModeService;
import com.edgesdn.config.ExperimentModeGuard;
import jakarta.validation.Valid;
import jakarta.validation.constraints.DecimalMax;
import jakarta.validation.constraints.DecimalMin;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import jakarta.validation.constraints.NotEmpty;
import com.edgesdn.recommendation.Recommendation;
import com.edgesdn.recommendation.RecommendationService;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

import java.security.Principal;
import java.util.List;
import java.util.Map;

/** ADMIN-only experiment exports; application behavior remains disabled unless explicitly enabled. */
@RestController
public class ExperimentController {
    public record Rq3ControlModeRequest(@NotNull ExperimentControlMode controlMode,
                                        @DecimalMin("0.0") @DecimalMax("1.0") Double theta,
                                        @Min(1) @jakarta.validation.constraints.Max(60) Integer consecutiveSamples,
                                        @NotBlank @Pattern(regexp = "exam_surge|placement_test|live_stream|overlapping_events")
                                        @Size(max = 80) String scenario,
                                        @NotEmpty List<@NotBlank @Size(max = 40) String> protectedClassIds,
                                        @Min(0) Integer repetitionIndex, @Min(0) Long seed) {
    }
    public enum Rq3Marker { CONGESTION_START, MITIGATION_APPLIED, CONGESTION_END }

    public record Rq3MarkerRequest(@NotNull Rq3Marker marker) {
    }

    private final EdgeProperties properties;
    private final ExperimentModeGuard guard;
    private final TwinVsLiveExportService export;
    private final RecommendationService recommendations;
    private final ExperimentControlModeService controlModes;
    private final ExperimentMetricRecorder metricRecorder;

    public ExperimentController(EdgeProperties properties, ExperimentModeGuard guard,
                                TwinVsLiveExportService export, RecommendationService recommendations,
                                ExperimentControlModeService controlModes,
                                ExperimentMetricRecorder metricRecorder) {
        this.properties = properties;
        this.guard = guard;
        this.export = export;
        this.recommendations = recommendations;
        this.controlModes = controlModes;
        this.metricRecorder = metricRecorder;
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

    @PostMapping("/api/experiments/control-mode")
    public ExperimentControlModeService.Session activateControlMode(
            @Valid @RequestBody Rq3ControlModeRequest request, Principal principal) {
        guard.requireEnabled("RQ3_CONTROL_MODE_" + request.controlMode(), principal.getName());
        ExperimentControlModeService.Session session = controlModes.activate(request.controlMode(),
                request.theta() == null ? 0.8 : request.theta(),
                request.consecutiveSamples() == null ? 5 : request.consecutiveSamples(),
                request.scenario(), request.protectedClassIds(),
                request.repetitionIndex() == null ? 0 : request.repetitionIndex(),
                request.seed() == null ? 0L : request.seed());
        metricRecorder.mark("scenario_start", session);
        return session;
    }

    @DeleteMapping("/api/experiments/control-mode")
    public Map<String, Object> deactivateControlMode(Principal principal) {
        ExperimentControlModeService.Session current = controlModes.current()
                .orElseThrow(() -> new com.edgesdn.common.Exceptions.ConflictException(
                        "No RQ3 control mode is active"));
        guard.requireEnabled("RQ3_CONTROL_MODE_" + current.controlMode(), principal.getName());
        metricRecorder.mark("scenario_end", current);
        return Map.of("endedSession", controlModes.deactivate());
    }

    @PostMapping("/api/experiments/control-mode/marker")
    public Map<String, String> markControlModeEvent(@Valid @RequestBody Rq3MarkerRequest request,
                                                    Principal principal) {
        ExperimentControlModeService.Session session = controlModes.current()
                .orElseThrow(() -> new com.edgesdn.common.Exceptions.ConflictException(
                        "No RQ3 control mode is active"));
        guard.requireEnabled("RQ3_MARKER_" + request.marker() + "_" + session.controlMode(), principal.getName());
        metricRecorder.mark(request.marker().name().toLowerCase(java.util.Locale.ROOT), session);
        return Map.of("status", "recorded", "marker", request.marker().name());
    }

    @GetMapping(value = "/api/experiments/rq3-metrics.csv", produces = "text/csv")
    public ResponseEntity<String> rq3Metrics(Principal principal) {
        guard.requireEnabled("RQ3_METRICS_EXPORT", principal.getName());
        return ResponseEntity.ok()
                .contentType(new MediaType("text", "csv"))
                .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename=rq3-metrics.csv")
                .body(metricRecorder.csv());
    }

    @GetMapping("/api/experiments/control-mode")
    public Map<String, Object> controlModeStatus() {
        return controlModes.current()
                .<Map<String, Object>>map(session -> Map.of("active", true, "session", session))
                .orElseGet(() -> Map.of("active", false));
    }

}
