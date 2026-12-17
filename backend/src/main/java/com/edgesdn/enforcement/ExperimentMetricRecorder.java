package com.edgesdn.enforcement;

import com.edgesdn.agent.AgentClient;
import com.edgesdn.agent.AgentModels.ProbeResult;
import com.edgesdn.config.ExperimentControlModeService;
import com.edgesdn.telemetry.TelemetryService;
import com.edgesdn.topology.TopologyService;
import com.edgesdn.twin.TrafficProfileBuilder;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;

@Service
public class ExperimentMetricRecorder {

    private static final Logger log = LoggerFactory.getLogger(ExperimentMetricRecorder.class);

    private final ExperimentControlModeService controlModes;
    private final ExperimentMetricSampleRepository samples;
    private final TelemetryService telemetry;
    private final TopologyService topology;
    private final TrafficProfileBuilder traffic;
    private final AgentClient agent;

    public ExperimentMetricRecorder(ExperimentControlModeService controlModes,
                                    ExperimentMetricSampleRepository samples, TelemetryService telemetry,
                                    TopologyService topology, TrafficProfileBuilder traffic, AgentClient agent) {
        this.controlModes = controlModes;
        this.samples = samples;
        this.telemetry = telemetry;
        this.topology = topology;
        this.traffic = traffic;
        this.agent = agent;
    }

    @Scheduled(fixedDelay = 1000, initialDelay = 5000)
    public void sample() {
        ExperimentControlModeService.Session session = controlModes.current().orElse(null);
        if (session == null) {
            return;
        }
        TelemetryService.TelemetrySnapshot snapshot = telemetry.latest();
        List<Double> rtts = new ArrayList<>();
        Double loss = null;
        try {
            List<ProbeResult> results = agent.liveProbe(traffic.probes(topology.require()).stream()
                    .filter(probe -> session.protectedClassIds().contains(probe.tag())).toList(), 1);
            results.forEach(result -> rtts.addAll(result.rttSamplesMs()));
            loss = results.stream().filter(result -> result.lossPct() != null)
                    .mapToDouble(ProbeResult::lossPct).average().stream().boxed().findFirst().orElse(null);
        } catch (RuntimeException e) {
            log.warn("RQ3 protected-traffic probe failed for session {}: {}", session.sessionId(), e.getMessage());
        }
        Double throughput = null;
        try {
            Map<String, Object> status = agent.liveTrafficStatus();
            Object byClass = status.get("deliveredByClass");
            if (byClass instanceof Map<?, ?> deliveredByClass) {
                double total = 0;
                boolean observed = false;
                for (String classId : session.protectedClassIds()) {
                    Object value = deliveredByClass.get(classId);
                    if (value instanceof Number number) {
                        total += number.doubleValue();
                        observed = true;
                    }
                }
                throughput = observed ? total : null;
            }
        } catch (RuntimeException e) {
            log.debug("RQ3 live throughput unavailable for session {}: {}", session.sessionId(), e.getMessage());
        }
        Double p50 = percentile(rtts, 0.50);
        Double p95 = percentile(rtts, 0.95);
        Double p99 = percentile(rtts, 0.99);
        Instant at = Instant.now();
        for (TelemetryService.LinkUtil link : snapshot.links()) {
            ExperimentMetricSample row = new ExperimentMetricSample();
            row.setSessionId(session.sessionId());
            row.setControlMode(session.controlMode().name());
            row.setScenario(session.scenario());
            row.setRepetitionIndex(session.repetitionIndex());
            row.setSeed(session.seed());
            row.setSampledAt(at);
            row.setLinkId(link.linkId());
            row.setUtilization(link.utilization());
            row.setThroughputMbps(throughput);
            row.setLatencyP50Ms(p50);
            row.setLatencyP95Ms(p95);
            row.setLatencyP99Ms(p99);
            row.setLossPct(loss);
            samples.save(row);
        }
    }

    public void mark(String marker, ExperimentControlModeService.Session session) {
        ExperimentMetricSample row = new ExperimentMetricSample();
        row.setSessionId(session.sessionId());
        row.setControlMode(session.controlMode().name());
        row.setScenario(session.scenario());
        row.setRepetitionIndex(session.repetitionIndex());
        row.setSeed(session.seed());
        row.setSampledAt(Instant.now());
        row.setEventMarker(marker);
        samples.save(row);
    }

    public String csv() {
        StringBuilder csv = new StringBuilder("session_id,control_mode,scenario,repetition_index,seed,sampled_at,link_id,utilization,throughput_mbps,"
                + "latency_p50_ms,latency_p95_ms,latency_p99_ms,loss_pct,event_marker\n");
        for (ExperimentMetricSample row : samples.findByOrderBySampledAtAscIdAsc()) {
            csv.append(cell(row.getSessionId())).append(',')
                    .append(cell(row.getControlMode())).append(',')
                    .append(cell(row.getScenario())).append(',')
                    .append(cell(row.getRepetitionIndex())).append(',')
                    .append(cell(row.getSeed())).append(',')
                    .append(cell(row.getSampledAt())).append(',')
                    .append(cell(row.getLinkId())).append(',')
                    .append(cell(row.getUtilization())).append(',')
                    .append(cell(row.getThroughputMbps())).append(',')
                    .append(cell(row.getLatencyP50Ms())).append(',')
                    .append(cell(row.getLatencyP95Ms())).append(',')
                    .append(cell(row.getLatencyP99Ms())).append(',')
                    .append(cell(row.getLossPct())).append(',')
                    .append(cell(row.getEventMarker())).append('\n');
        }
        return csv.toString();
    }

    static Double percentile(List<Double> values, double percentile) {
        if (values.isEmpty()) {
            return null;
        }
        List<Double> sorted = values.stream().sorted(Comparator.naturalOrder()).toList();
        int index = Math.max(0, (int) Math.ceil(percentile * sorted.size()) - 1);
        return sorted.get(index);
    }

    private static String cell(Object value) {
        if (value == null) return "";
        String text = value.toString();
        return "\"" + text.replace("\"", "\"\"") + "\"";
    }
}
