package com.edgesdn.recommendation;

import com.edgesdn.common.Exceptions.BadRequestException;
import com.edgesdn.config.ExperimentModeGuard;
import com.edgesdn.prediction.PredictionModels.ForecastRun;
import com.edgesdn.prediction.PredictionService;
import jakarta.validation.Valid;
import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.security.Principal;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/recommendations")
public class RecommendationController {

    public record EvaluateRequest(@Pattern(regexp = "(?i)^(UDP|TCP)$") String protocol,
                                  @Pattern(regexp = "RQ2_TWIN_FIDELITY") String experimentMode,
                                  @Min(1) @Max(16) Integer parallelStreams,
                                  @Pattern(regexp = "[1-9][0-9]*(K|M)?") String windowSize,
                                  @Size(max = 6) Map<String, Double> demands) {
    }

    public record ApproveRequest(Long candidateId, @Size(max = 1000) String comment) {
    }

    public record RejectRequest(@Size(max = 1000) String reason) {
    }

    private final RecommendationService service;
    private final ApprovalService approval;
    private final PredictionService predictions;
    private final ExperimentModeGuard experimentMode;

    public RecommendationController(RecommendationService service, ApprovalService approval,
                                    PredictionService predictions, ExperimentModeGuard experimentMode) {
        this.service = service;
        this.approval = approval;
        this.predictions = predictions;
        this.experimentMode = experimentMode;
    }

    @GetMapping
    public List<Recommendation> list(@RequestParam(required = false) RecommendationStatus status) {
        return service.list(status);
    }

    @GetMapping("/{id}")
    public RecommendationService.RecommendationView get(@PathVariable long id) {
        return service.view(id);
    }

    /** Runs a forecast immediately; if congestion is predicted a recommendation pipeline starts. */
    @PostMapping("/evaluate")
    public Map<String, Object> evaluateNow(@RequestBody(required = false) @Valid EvaluateRequest request,
                                           Principal principal) {
        String protocol = request == null || request.protocol() == null
                ? "UDP" : request.protocol().toUpperCase(java.util.Locale.ROOT);
        String mode = request == null ? null : request.experimentMode();
        if ("TCP".equals(protocol) && mode == null) {
            throw new BadRequestException("TCP evaluation requires the RQ2_TWIN_FIDELITY experiment mode");
        }
        Map<String, Double> demands = request == null || request.demands() == null
                ? Map.of() : request.demands();
        if (mode != null && demands.isEmpty()) {
            throw new BadRequestException("RQ2_TWIN_FIDELITY evaluation requires an explicit traffic demand profile");
        }
        if (mode == null && !demands.isEmpty()) {
            throw new BadRequestException("An experimental traffic demand profile requires RQ2_TWIN_FIDELITY mode");
        }
        if (mode != null) {
            experimentMode.requireEnabled("RQ2_TWIN_FIDELITY_" + protocol, principal.getName());
        }
        int parallelStreams = request == null || request.parallelStreams() == null
                ? ("TCP".equals(protocol) ? 4 : 1) : request.parallelStreams();
        String windowSize = request == null || request.windowSize() == null ? "256K" : request.windowSize();
        ForecastRun run = predictions.runOnce(true, protocol, parallelStreams, windowSize, demands);
        return Map.of("runId", run.runId(), "provider", run.provider(), "forecasts", run.forecasts().size(),
                "workloadProtocol", protocol, "parallelStreams", parallelStreams, "windowSize", windowSize);
    }

    /** candidateId is optional: omit it to approve the recommended candidate, or pass the alternative's id. */
    @PostMapping("/{id}/approve")
    public Recommendation approve(@PathVariable long id, @RequestBody(required = false) ApproveRequest body,
                                  Principal principal) {
        return approval.approve(id, body == null ? null : body.candidateId(), principal.getName(),
                body == null ? null : body.comment(), false);
    }

    @PostMapping("/{id}/reject")
    public Recommendation reject(@PathVariable long id, @RequestBody(required = false) RejectRequest body,
                                 Principal principal) {
        return approval.reject(id, principal.getName(), body == null ? null : body.reason());
    }
}
