package com.edgesdn.agent;

import com.edgesdn.routing.FlowSpec;
import com.edgesdn.routing.MeterSpec;

import java.util.List;
import java.util.Map;

/** Request/response bodies of the twin-agent REST API (see twin-agent/agent/models.py). */
public final class AgentModels {

    private AgentModels() {
    }

    public record PortCounters(long rxBytes, long txBytes) {
    }

    /** switches: switch name -> (port number as string -> counters). */
    public record PortStatsResponse(double timestamp, Map<String, Map<String, PortCounters>> switches) {
    }

    /** One UDP stream (iperf) from src host to dst host; tag = traffic class id. */
    public record TrafficFlow(String tag, String src, String dst, double rateMbps) {
    }

    /** One ping probe; tag = traffic class id. */
    public record ProbePair(String tag, String src, String dst) {
    }

    public record TwinRequest(List<FlowSpec> flows, List<MeterSpec> meters, List<TrafficFlow> traffic,
                              List<ProbePair> probes, int durationSec, String protocol, int parallelStreams,
                              String windowSize) {
        public TwinRequest(List<FlowSpec> flows, List<MeterSpec> meters, List<TrafficFlow> traffic,
                           List<ProbePair> probes, int durationSec, String protocol) {
            this(flows, meters, traffic, probes, durationSec, protocol, 1, "256K");
        }

        public TwinRequest(List<FlowSpec> flows, List<MeterSpec> meters, List<TrafficFlow> traffic,
                           List<ProbePair> probes, int durationSec) {
            this(flows, meters, traffic, probes, durationSec, "UDP", 1, "256K");
        }
    }

    public record FlowResult(String tag, String src, String dst, double offeredMbps, Double deliveredMbps,
                             Double lossPct, Integer tcpRetransmissions) {
        public FlowResult(String tag, String src, String dst, double offeredMbps, Double deliveredMbps,
                          Double lossPct) {
            this(tag, src, dst, offeredMbps, deliveredMbps, lossPct, null);
        }
    }

    public record ProbeResult(String tag, String src, String dst, Double avgRttMs, Double lossPct,
                              List<Double> rttSamplesMs) {
        public ProbeResult(String tag, String src, String dst, Double avgRttMs, Double lossPct) {
            this(tag, src, dst, avgRttMs, lossPct, List.of());
        }
    }

    public record TwinResult(Map<String, Double> linkUtilization, double maxLinkUtilization,
                             List<FlowResult> flows, List<ProbeResult> probes, List<String> warnings,
                             double measuredSec) {
    }

    public record LiveProbeRequest(List<ProbePair> pairs, int count) {
    }

    public record LiveProbeResponse(List<ProbeResult> probes) {
    }

    public record LiveTrafficRequest(List<TrafficFlow> traffic, int durationSec, String protocol,
                                     String experimentId, int parallelStreams, String windowSize) {
        public LiveTrafficRequest(List<TrafficFlow> traffic, int durationSec, String protocol,
                                  String experimentId) {
            this(traffic, durationSec, protocol, experimentId, 1, "256K");
        }

        public LiveTrafficRequest(List<TrafficFlow> traffic, int durationSec) {
            this(traffic, durationSec, "UDP", null, 1, "256K");
        }
    }
}
