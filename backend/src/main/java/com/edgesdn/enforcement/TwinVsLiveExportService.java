package com.edgesdn.enforcement;

import com.edgesdn.common.JsonCodec;
import com.edgesdn.recommendation.Recommendation;
import com.edgesdn.recommendation.RecommendationCandidate;
import com.edgesdn.recommendation.RecommendationCandidateRepository;
import com.edgesdn.recommendation.RecommendationRepository;
import com.edgesdn.twin.KpiSummary;
import org.springframework.stereotype.Service;

import java.util.List;

@Service
public class TwinVsLiveExportService {
    private static final String HEADER = "source,n,experiment_id,enforcement_id,candidate_id,recommendation_id,"
            + "affected_link_id,enforcement_started_at,"
            + "recommendation_created_at,sample_phase,t_offset_sec,sampled_at_utc,workload_protocol,"
            + "workload_parallel_streams,workload_window_size,action_type,"
            + "traffic_class,offered_mbps,"
            + "live_target_link_util,live_max_link_util,live_avg_latency_ms,live_loss_pct,live_delivered_mbps,"
            + "live_tcp_retransmissions,"
            + "baseline_twin_target_link_util,baseline_twin_max_link_util,baseline_twin_latency_ms,"
            + "baseline_twin_loss_pct,baseline_twin_delivered_mbps,twin_target_link_util,twin_max_link_util,"
            + "twin_latency_ms,twin_loss_pct,twin_delivered_mbps";

    private final EnforcementRepository enforcements;
    private final LiveKpiSampleRepository samples;
    private final RecommendationRepository recommendations;
    private final RecommendationCandidateRepository candidates;
    private final JsonCodec json;

    public TwinVsLiveExportService(EnforcementRepository enforcements, LiveKpiSampleRepository samples,
                                   RecommendationRepository recommendations,
                                   RecommendationCandidateRepository candidates, JsonCodec json) {
        this.enforcements = enforcements;
        this.samples = samples;
        this.recommendations = recommendations;
        this.candidates = candidates;
        this.json = json;
    }

    public String csv() {
        StringBuilder out = new StringBuilder(HEADER).append('\n');
        for (Enforcement enforcement : enforcements.findAll()) {
            if (enforcement.getId() == null) continue;
            RecommendationCandidate candidate = enforcement.getCandidateId() == null ? null
                    : candidates.findById(enforcement.getCandidateId()).orElse(null);
            Recommendation recommendation = enforcement.getRecommendationId() == null ? null
                    : recommendations.findById(enforcement.getRecommendationId()).orElse(null);
            KpiSummary predicted = candidate == null ? null : readKpi(candidate.getTwinKpiJson());
            KpiSummary baselineTwin = recommendation == null ? null : readKpi(recommendation.getBaselineKpiJson());
            List<LiveKpiSample> enforcementSamples = samples.findByEnforcementIdOrderByOffsetSecAscIdAsc(enforcement.getId());
            if (enforcementSamples.isEmpty()) {
                out.append(row("simulation", 0, null, enforcement.getId(),
                        candidate == null ? enforcement.getCandidateId() : candidate.getId(),
                        recommendation == null ? enforcement.getRecommendationId() : recommendation.getId(),
                        enforcement.getTargetLinkId(), enforcement.getStartedAt(),
                        recommendation == null ? null : recommendation.getCreatedAt(), "missing_live_sample",
                        null, null, null, recommendation == null ? null : recommendation.getWorkloadParallelStreams(),
                        recommendation == null ? null : recommendation.getWorkloadWindowSize(),
                        enforcement.getActionType(), enforcement.getTrafficClass(),
                        null, null, null, null, null, null, null,
                        baselineTwin == null ? null : baselineTwin.targetLinkUtil(),
                        baselineTwin == null ? null : baselineTwin.maxLinkUtil(),
                        baselineTwin == null ? null : baselineTwin.protectedLatencyMs(),
                        baselineTwin == null ? null : baselineTwin.protectedLossPct(),
                        baselineTwin == null ? null : baselineTwin.protectedDeliveredMbps(),
                        predicted == null ? null : predicted.targetLinkUtil(),
                        predicted == null ? null : predicted.maxLinkUtil(),
                        predicted == null ? null : predicted.protectedLatencyMs(),
                        predicted == null ? null : predicted.protectedLossPct(),
                        predicted == null ? null : predicted.protectedDeliveredMbps()));
            }
            for (LiveKpiSample sample : enforcementSamples) {
                out.append(row("simulation", 1, sample.getExperimentId(), enforcement.getId(),
                        candidate == null ? enforcement.getCandidateId() : candidate.getId(),
                        recommendation == null ? enforcement.getRecommendationId() : recommendation.getId(),
                        enforcement.getTargetLinkId(), enforcement.getStartedAt(),
                        recommendation == null ? null : recommendation.getCreatedAt(),
                        sample.getSamplePhase(), sample.getOffsetSec(),
                        sample.getSampledAt(), sample.getWorkloadProtocol(),
                        recommendation == null ? null : recommendation.getWorkloadParallelStreams(),
                        recommendation == null ? null : recommendation.getWorkloadWindowSize(),
                        enforcement.getActionType(),
                        enforcement.getTrafficClass(), sample.getOfferedMbps(), sample.getTargetLinkUtil(),
                        sample.getMaxLinkUtil(), sample.getAvgLatencyMs(), sample.getLossPct(),
                        sample.getDeliveredMbps(), sample.getTcpRetransmissions(),
                        baselineTwin == null ? null : baselineTwin.targetLinkUtil(),
                        baselineTwin == null ? null : baselineTwin.maxLinkUtil(),
                        baselineTwin == null ? null : baselineTwin.protectedLatencyMs(),
                        baselineTwin == null ? null : baselineTwin.protectedLossPct(),
                        baselineTwin == null ? null : baselineTwin.protectedDeliveredMbps(),
                        predicted == null ? null : predicted.targetLinkUtil(),
                        predicted == null ? null : predicted.maxLinkUtil(),
                        predicted == null ? null : predicted.protectedLatencyMs(),
                        predicted == null ? null : predicted.protectedLossPct(),
                        predicted == null ? null : predicted.protectedDeliveredMbps()));
            }
        }
        return out.toString();
    }

    private KpiSummary readKpi(String value) {
        if (value == null || value.isBlank()) return null;
        try {
            return json.read(value, KpiSummary.class);
        } catch (RuntimeException ex) {
            throw new IllegalStateException("Could not parse persisted twin KPI snapshot", ex);
        }
    }

    private static String row(Object... fields) {
        StringBuilder line = new StringBuilder();
        for (int i = 0; i < fields.length; i++) {
            if (i > 0) line.append(',');
            Object field = fields[i];
            if (field == null) { line.append("NA"); continue; }
            String value = field.toString();
            if (field instanceof java.time.Instant instant) value = instant.toString();
            if (value.contains(",") || value.contains("\"") || value.contains("\n")) {
                line.append('"').append(value.replace("\"", "\"\"")).append('"');
            } else line.append(value);
        }
        return line.append('\n').toString();
    }
}
