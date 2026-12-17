package com.edgesdn.enforcement;

import com.edgesdn.agent.AgentClient;
import com.edgesdn.agent.AgentModels.ProbePair;
import com.edgesdn.agent.AgentModels.ProbeResult;
import com.edgesdn.config.EdgeProperties;
import com.edgesdn.telemetry.TelemetryService;
import com.edgesdn.topology.TopologyIndex;
import com.edgesdn.twin.TrafficProfileBuilder;
import org.springframework.stereotype.Component;

import java.time.Instant;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Collects live-network KPIs: link utilisation from telemetry + latency/loss from ping probes. */
@Component
public class LiveKpiCollector {

    public record LiveKpi(Instant at, Double targetLinkUtil, Double maxLinkUtil, Double avgLatencyMs,
                          Double avgProbeLossPct, Double deliveredMbps, String workloadProtocol,
                          Double offeredMbps, Integer tcpRetransmissions, String experimentId,
                          List<String> warnings) {
    }

    private final TelemetryService telemetry;
    private final AgentClient agent;
    private final TrafficProfileBuilder traffic;
    private final EdgeProperties props;
    private final LiveKpiSampleRepository samples;

    public LiveKpiCollector(TelemetryService telemetry, AgentClient agent, TrafficProfileBuilder traffic,
                            EdgeProperties props, LiveKpiSampleRepository samples) {
        this.telemetry = telemetry;
        this.agent = agent;
        this.traffic = traffic;
        this.props = props;
        this.samples = samples;
    }

    public LiveKpi collect(TopologyIndex t, String targetLinkId, Set<String> excludedClasses,
                           Long enforcementId, Instant enforcementStartedAt, String samplePhase) {
        List<String> warnings = new ArrayList<>();
        Map<String, Double> utils = telemetry.latestLinkUtilization();
        if (telemetry.isStale()) {
            warnings.add("Telemetry is stale; utilisation values may be old");
        }
        Double target = utils.get(targetLinkId);
        Double max = utils.values().stream().max(Double::compare).orElse(null);

        List<ProbePair> probes = traffic.probes(t).stream().filter(p -> !excludedClasses.contains(p.tag())).toList();
        Double latency = null;
        Double loss = null;
        if (!probes.isEmpty()) {
            try {
                List<ProbeResult> res = agent.liveProbe(probes, props.getMonitoring().getProbeCount());
                latency = res.stream().filter(r -> r.avgRttMs() != null).mapToDouble(ProbeResult::avgRttMs)
                        .average().stream().boxed().findFirst().orElse(null);
                loss = res.stream().filter(r -> r.lossPct() != null).mapToDouble(ProbeResult::lossPct)
                        .average().stream().boxed().findFirst().orElse(null);
            } catch (Exception e) {
                warnings.add("Live probe failed: " + e.getMessage());
            }
        }
        Double delivered = null;
        Double offered = null;
        Integer tcpRetransmissions = null;
        String protocol = null;
        String experimentId = null;
        if (props.isExperimentMode()) {
            try {
                Map<String, Object> live = agent.liveTrafficStatus();
                delivered = protectedDelivered(live, excludedClasses);
                offered = number(live.get("offeredMbps"));
                Double retransmissions = number(live.get("tcpRetransmissions"));
                tcpRetransmissions = retransmissions == null ? null : retransmissions.intValue();
                Object rawProtocol = live.get("protocol");
                protocol = rawProtocol == null ? null : rawProtocol.toString();
                Object rawExperimentId = live.get("experimentId");
                experimentId = rawExperimentId == null ? null : rawExperimentId.toString();
            } catch (Exception e) {
                warnings.add("Live traffic status unavailable: " + e.getMessage());
            }
        }
        Instant at = Instant.now();
        LiveKpi sample = new LiveKpi(at, target, max, latency, loss, delivered, protocol, offered,
                tcpRetransmissions, experimentId, warnings);
        if (enforcementId != null) {
            LiveKpiSample row = new LiveKpiSample();
            row.setEnforcementId(enforcementId);
            row.setExperimentId(experimentId);
            row.setSamplePhase(samplePhase);
            row.setOffsetSec(enforcementStartedAt == null ? 0 : Math.max(0,
                    Duration.between(enforcementStartedAt, at).toSeconds()));
            row.setTargetLinkUtil(target);
            row.setMaxLinkUtil(max);
            row.setAvgLatencyMs(latency);
            row.setLossPct(loss);
            row.setDeliveredMbps(delivered);
            row.setWorkloadProtocol(protocol);
            row.setOfferedMbps(offered);
            row.setTcpRetransmissions(tcpRetransmissions);
            row.setSampledAt(at);
            samples.save(row);
        }
        return sample;
    }

    private static Double number(Object value) {
        return value instanceof Number n ? n.doubleValue() : null;
    }

    private static Double protectedDelivered(Map<String, Object> live, Set<String> excludedClasses) {
        Object raw = live.get("deliveredByClass");
        if (raw instanceof Map<?, ?> byClass) {
            double total = 0;
            boolean observed = false;
            for (Map.Entry<?, ?> entry : byClass.entrySet()) {
                if (excludedClasses.contains(String.valueOf(entry.getKey()))) continue;
                Double value = number(entry.getValue());
                if (value != null) { total += value; observed = true; }
            }
            return observed ? total : null;
        }
        return excludedClasses.isEmpty() ? number(live.get("deliveredMbps")) : null;
    }
}
