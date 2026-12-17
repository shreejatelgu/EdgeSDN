package com.edgesdn.recommendation;

import com.edgesdn.config.ExperimentControlMode;
import com.edgesdn.config.ExperimentControlModeService;
import com.edgesdn.enforcement.ExperimentMetricRecorder;
import com.edgesdn.telemetry.TelemetryService;
import com.edgesdn.topology.TopologyService;
import com.edgesdn.topology.TopologyModels.LinkInfo;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import java.time.Instant;

@Service
public class ReactiveThresholdService {

    private static final Logger log = LoggerFactory.getLogger(ReactiveThresholdService.class);

    private final ExperimentControlModeService controlModes;
    private final TelemetryService telemetry;
    private final TopologyService topology;
    private final RecommendationPipeline pipeline;
    private final ExperimentMetricRecorder metricRecorder;

    private String sessionId;
    private Instant lastSampleAt;
    private int consecutiveAboveThreshold;
    private boolean applied;

    public ReactiveThresholdService(ExperimentControlModeService controlModes, TelemetryService telemetry,
                                    TopologyService topology, RecommendationPipeline pipeline,
                                    ExperimentMetricRecorder metricRecorder) {
        this.controlModes = controlModes;
        this.telemetry = telemetry;
        this.topology = topology;
        this.pipeline = pipeline;
        this.metricRecorder = metricRecorder;
    }

    @Scheduled(fixedDelay = 1000, initialDelay = 5000)
    public synchronized void sample() {
        ExperimentControlModeService.Session session = controlModes.current().orElse(null);
        if (session == null || session.controlMode() != ExperimentControlMode.REACTIVE_THRESHOLD) {
            reset();
            return;
        }
        if (!session.sessionId().equals(sessionId)) {
            reset();
            sessionId = session.sessionId();
        }
        if (applied) {
            return;
        }
        TelemetryService.TelemetrySnapshot snapshot = telemetry.latest();
        if (snapshot.stale() || snapshot.polledAt() == null || snapshot.polledAt().equals(lastSampleAt)) {
            return;
        }
        lastSampleAt = snapshot.polledAt();
        TelemetryService.LinkUtil busiest = snapshot.links().stream()
                .max(java.util.Comparator.comparingDouble(TelemetryService.LinkUtil::utilization))
                .orElse(null);
        if (busiest == null || busiest.utilization() < session.theta()) {
            if (consecutiveAboveThreshold > 0) {
                metricRecorder.mark("congestion_end", session);
            }
            consecutiveAboveThreshold = 0;
            return;
        }
        if (consecutiveAboveThreshold == 0) {
            metricRecorder.mark("congestion_start", session);
        }
        consecutiveAboveThreshold++;
        if (consecutiveAboveThreshold < session.consecutiveSamples()) {
            return;
        }
        LinkInfo target = topology.require().link(busiest.linkId());
        try {
            pipeline.runReactiveThreshold(session, target, busiest.utilization());
            applied = true;
        } catch (RuntimeException e) {
            log.error("REACTIVE_THRESHOLD session {} failed to apply its first reroute", session.sessionId(), e);
            throw e;
        }
    }

    private void reset() {
        sessionId = null;
        lastSampleAt = null;
        consecutiveAboveThreshold = 0;
        applied = false;
    }
}
