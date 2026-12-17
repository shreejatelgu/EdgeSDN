package com.edgesdn.recommendation;

import com.edgesdn.agent.AgentModels.ProbePair;
import com.edgesdn.agent.AgentModels.TrafficFlow;
import com.edgesdn.agent.AgentModels.TwinResult;
import com.edgesdn.audit.AuditService;
import com.edgesdn.audit.AuditType;
import com.edgesdn.common.JsonCodec;
import com.edgesdn.config.ExperimentControlMode;
import com.edgesdn.config.ExperimentControlModeService;
import com.edgesdn.enforcement.Enforcement;
import com.edgesdn.enforcement.EnforcementRepository;
import com.edgesdn.enforcement.EnforcementStatus;
import com.edgesdn.policy.PolicyConfig;
import com.edgesdn.policy.PolicyService;
import com.edgesdn.prediction.PredictionModels.LinkForecast;
import com.edgesdn.recommendation.ScoringService.ScoreResult;
import com.edgesdn.routing.FlowSpec;
import com.edgesdn.routing.MeterSpec;
import com.edgesdn.telemetry.TelemetryService;
import com.edgesdn.topology.TopologyIndex;
import com.edgesdn.topology.TopologyModels.LinkInfo;
import com.edgesdn.topology.TopologyModels.TrafficClass;
import com.edgesdn.topology.TopologyService;
import com.edgesdn.twin.KpiCalculator;
import com.edgesdn.twin.KpiSummary;
import com.edgesdn.twin.TrafficProfileBuilder;
import com.edgesdn.twin.TwinService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Component;

import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The digital-twin-gated decision pipeline (runs asynchronously, one at a time):
 * <pre>
 * predicted demand -> candidates -> twin(baseline) + twin(each candidate) -> KPIs -> score -> rank
 *   -> select + alternative -> explanations + human impact -> PENDING_APPROVAL -> (auto-approval policy)
 * </pre>
 * A candidate that could not be simulated is never selectable.
 */
@Component
public class RecommendationPipeline {

    private static final Logger log = LoggerFactory.getLogger(RecommendationPipeline.class);

    private final RecommendationRepository recs;
    private final RecommendationCandidateRepository cands;
    private final TopologyService topology;
    private final TelemetryService telemetry;
    private final EnforcementRepository enforcements;
    private final CandidateGenerator generator;
    private final TrafficProfileBuilder traffic;
    private final TwinService twin;
    private final KpiCalculator kpi;
    private final ScoringService scoring;
    private final ExplanationService explanations;
    private final HumanImpactTranslator impact;
    private final ApprovalService approval;
    private final PolicyService policies;
    private final AuditService audit;
    private final JsonCodec json;

    public RecommendationPipeline(RecommendationRepository recs, RecommendationCandidateRepository cands,
                                  TopologyService topology, TelemetryService telemetry,
                                  EnforcementRepository enforcements, CandidateGenerator generator,
                                  TrafficProfileBuilder traffic, TwinService twin, KpiCalculator kpi,
                                  ScoringService scoring, ExplanationService explanations,
                                  HumanImpactTranslator impact, ApprovalService approval, PolicyService policies,
                                  AuditService audit, JsonCodec json) {
        this.recs = recs;
        this.cands = cands;
        this.topology = topology;
        this.telemetry = telemetry;
        this.enforcements = enforcements;
        this.generator = generator;
        this.traffic = traffic;
        this.twin = twin;
        this.kpi = kpi;
        this.scoring = scoring;
        this.explanations = explanations;
        this.impact = impact;
        this.approval = approval;
        this.policies = policies;
        this.audit = audit;
        this.json = json;
    }

    @Async("pipelineExecutor")
    public void run(long recId, LinkForecast forecast, String workloadProtocol,
                    int parallelStreams, String windowSize, Map<String, Double> experimentDemands) {
        try {
            execute(recId, forecast, workloadProtocol, parallelStreams, windowSize, experimentDemands);
        } catch (Exception e) {
            log.warn("Recommendation pipeline {} failed: {}", recId, e.getMessage(), e);
            recs.findById(recId).ifPresent(r -> {
                r.setStatus(RecommendationStatus.FAILED);
                r.setFailureReason(JsonCodec.truncate("Pipeline failed: " + e.getMessage(), 2000));
                r.setUpdatedAt(Instant.now());
                recs.save(r);
            });
            audit.record(AuditType.RECOMMENDATION_FAILED, "SYSTEM", recId, null,
                    "Pipeline failed: " + e.getMessage(), null);
        }
    }

    private void execute(long recId, LinkForecast f, String workloadProtocol,
                         int parallelStreams, String windowSize, Map<String, Double> experimentDemands) {
        Recommendation r = recs.findById(recId).orElseThrow();
        PolicyConfig p = policies.get();
        TopologyIndex t = topology.require();
        LinkInfo target = t.link(r.getTargetLinkId());
        boolean twinGate = !ExperimentControlMode.EDGE_NO_TWIN_GATE.name().equals(r.getControlMode());

        // ---- current network state: active actions and the resulting class paths
        List<Enforcement> active = enforcements.findByStatusIn(EnforcementStatus.ACTIVE);
        Map<String, List<String>> classPaths = new LinkedHashMap<>();
        for (TrafficClass c : t.trafficClasses()) {
            classPaths.put(c.id(), t.baselinePath(c));
        }
        Set<String> classesWithAction = new HashSet<>();
        List<FlowSpec> activeFlows = new ArrayList<>();
        List<MeterSpec> activeMeters = new ArrayList<>();
        for (Enforcement e : active) {
            classesWithAction.add(e.getTrafficClass());
            activeFlows.addAll(json.readList(e.getFlowsJson(), JsonCodec.FLOW_LIST));
            activeMeters.addAll(json.readList(e.getMetersJson(), JsonCodec.METER_LIST));
            if (e.getActionType() == ActionType.REROUTE) {
                List<String> path = json.readList(e.getPathJson(), JsonCodec.STRING_LIST);
                if (!path.isEmpty()) {
                    classPaths.put(e.getTrafficClass(), path);
                }
            }
        }

        // ---- predicted demand and candidates
        Map<String, Double> demand = experimentDemands.isEmpty()
                ? traffic.predictedClassDemand(t, telemetry.latestGroupDemandMbps(), target,
                f.predictedUtilization(), classPaths)
                : new LinkedHashMap<>(experimentDemands);
        r.setClassDemandJson(json.write(demand));
        r.setWeightsJson(json.write(Map.of("improvement", p.getWeightImprovement(),
                "confidence", p.getWeightConfidence(), "risk", p.getWeightRisk())));
        r = recs.save(r);

        List<CandidateAction> actions = generator.generate(recId, t, target, classPaths, classesWithAction, demand, p);
        if (actions.isEmpty()) {
            if (twinGate) {
                finishNoAction(r, List.of(), p);
            } else {
                finishNoTwinAction(r);
            }
            return;
        }

        // ---- digital twin: baseline (current rules) + every candidate under identical predicted traffic
        List<TrafficFlow> flows = traffic.flows(t, demand);
        List<ProbePair> probes = traffic.probes(t);
        TwinResult baseRes = null;
        KpiSummary baseKpi = null;
        if (twinGate) {
            baseRes = twin.simulate(t, activeFlows, activeMeters, List.of(), List.of(), flows, probes,
                    workloadProtocol, parallelStreams, windowSize);
            baseKpi = kpi.summarize(baseRes, target.id(), Set.of());
            r.setBaselineKpiJson(JsonCodec.truncate(json.write(baseKpi), 20000));
            r = recs.save(r);
            audit.record(AuditType.TWIN_SIMULATED, "SYSTEM:twin", recId, null,
                    String.format("Twin baseline: %s at %.0f%%, busiest link %.0f%%", target.id(),
                            pctOrZero(baseKpi.targetLinkUtil()), baseKpi.maxLinkUtil() * 100), baseKpi);
        } else {
            r.setBaselineKpiJson(null);
            recs.save(r);
        }

        List<Scored> scored = new ArrayList<>();
        for (CandidateAction a : actions) {
            RecommendationCandidate c = new RecommendationCandidate();
            c.setRecommendationId(recId);
            c.setActionType(a.type());
            c.setTrafficClass(a.trafficClass().id());
            c.setDescription(JsonCodec.truncate(a.description(), 500));
            c.setPathJson(json.write(a.path()));
            c.setBaselinePathJson(json.write(a.baselinePath()));
            c.setRateKbps(a.rateKbps());
            c.setFlowsJson(json.write(a.flows()));
            c.setMetersJson(json.write(a.meters()));
            c.setConfidence(f.confidence());
            Scored s;
            if (!twinGate) {
                double heuristicScore = a.type() == ActionType.REROUTE ? 1.0 : 0.0;
                c.setSimulated(false);
                c.setNote("UNSIMULATED: static heuristic ranks REROUTE first, then class demand descending, then class ID.");
                c.setRawImprovement(0);
                c.setKpiImprovement(0);
                c.setRisk(0);
                c.setScore(heuristicScore);
                c.setStatus(CandidateStatus.SELECTABLE);
                ScoreResult staticScore = new ScoreResult(0, 0, 0, f.confidence(), heuristicScore,
                        Map.of(), Map.of());
                s = new Scored(c, a, null, null, staticScore);
                c = cands.save(c);
                s = new Scored(c, s.action(), null, null, staticScore);
                scored.add(s);
                continue;
            }
            try {
                TwinResult res = twin.simulate(t, activeFlows, activeMeters, a.flows(), a.meters(), flows, probes,
                        workloadProtocol, parallelStreams, windowSize);
                Set<String> limited = a.type() == ActionType.RATE_LIMIT ? Set.of(a.trafficClass().id()) : Set.of();
                KpiSummary ck = kpi.summarize(res, target.id(), limited);
                // Compare like with like: exclude the limited class from the baseline's protected KPIs too.
                KpiSummary bk = limited.isEmpty() ? baseKpi : kpi.summarize(baseRes, target.id(), limited);
                ScoreResult sr = scoring.score(t, a, bk, ck, f.confidence(), demand, p);
                c.setTwinKpiJson(JsonCodec.truncate(json.write(ck), 20000));
                c.setRawImprovement(sr.rawImprovement());
                c.setKpiImprovement(sr.kpiImprovement());
                c.setRisk(sr.risk());
                c.setScore(sr.score());
                c.setImprovementBreakdownJson(json.write(sr.improvementBreakdown()));
                c.setRiskBreakdownJson(json.write(sr.riskBreakdown()));
                c.setStatus(sr.rawImprovement() > p.getMinImprovement() ? CandidateStatus.SELECTABLE : CandidateStatus.NO_GAIN);
                s = new Scored(c, a, bk, ck, sr);
            } catch (Exception ex) {
                c.setStatus(CandidateStatus.SIMULATION_FAILED);
                c.setNote(JsonCodec.truncate(ex.getMessage(), 1000));
                c.setScore(-1);
                s = new Scored(c, a, baseKpi, null, null);
            }
            c = cands.save(c);
            s = new Scored(c, s.action(), s.baseKpi(), s.kpi(), s.score());
            scored.add(s);
            audit.record(AuditType.TWIN_SIMULATED, "SYSTEM:twin", recId, null,
                    s.score() == null
                            ? "Twin could not simulate: " + a.description() + " (" + c.getNote() + ")"
                            : String.format("Twin: %s -> score %.3f (improvement %.3f, risk %.3f, %s)", a.description(),
                            c.getScore(), c.getKpiImprovement(), c.getRisk(), c.getStatus()),
                    s.kpi());
        }

        // ---- rank: selectable first by score (tie: lower risk), then the rest by score
        Comparator<Scored> byScore = twinGate
                ? Comparator.comparingInt((Scored s) -> s.entity().getStatus() == CandidateStatus.SELECTABLE ? 0 : 1)
                .thenComparing(Comparator.comparingDouble((Scored s) -> s.entity().getScore()).reversed())
                .thenComparingDouble(s -> s.entity().getRisk())
                : Comparator.comparingInt((Scored s) -> s.action().type() == ActionType.REROUTE ? 0 : 1)
                .thenComparing(Comparator.comparingDouble(
                        (Scored s) -> demand.getOrDefault(s.action().trafficClass().id(), 0.0)).reversed())
                .thenComparing(s -> s.action().trafficClass().id());
        scored.sort(byScore);
        for (int i = 0; i < scored.size(); i++) {
            RecommendationCandidate c = scored.get(i).entity();
            c.setRankNo(i + 1);
            cands.save(c);
        }

        Scored selected = scored.get(0);
        if (selected.entity().getStatus() != CandidateStatus.SELECTABLE) {
            finishNoAction(r, scored, p);
            return;
        }
        Scored alternative = scored.size() > 1 ? scored.get(1) : null;

        r = recs.findById(recId).orElseThrow();
        r.setSelectedCandidateId(selected.entity().getId());
        r.setAlternativeCandidateId(alternative == null ? null : alternative.entity().getId());
        if (selected.entity().isSimulated()) {
            r.setWhySelected(JsonCodec.truncate(explanations.whySelected(selected, p), 4000));
            r.setWhyNotAlternative(JsonCodec.truncate(explanations.whyNotAlternative(selected, alternative, p), 4000));
            r.setCounterfactual(JsonCodec.truncate(explanations.counterfactual(selected, alternative, p), 4000));
        } else {
            r.setWhySelected("Selected by EDGE_NO_TWIN_GATE static heuristic: REROUTE before RATE_LIMIT, "
                    + "then class demand descending and traffic-class ID ascending. "
                    + "The candidate was not simulated in the digital twin.");
            r.setWhyNotAlternative("Candidates were ranked by action type, measured class demand, then traffic-class ID.");
            r.setCounterfactual("Not computed: candidates were not simulated in the digital twin.");
        }
        r.setHumanImpact(JsonCodec.truncate(impact.translate(t, f, selected, classPaths), 4000));
        r.setApprovalMode(p.getApprovalMode().name());
        r.setStatus(RecommendationStatus.PENDING_APPROVAL);
        r.setExpiresAt(Instant.now().plus(Duration.ofMinutes(p.getRecommendationTtlMinutes())));
        r.setUpdatedAt(Instant.now());
        recs.save(r);
        audit.record(AuditType.RECOMMENDATION_READY, "SYSTEM", recId, null,
                String.format("Recommendation ready: %s (score %.3f)", selected.action().description(),
                        selected.entity().getScore()),
                Map.of("whySelected", r.getWhySelected(), "whyNotAlternative", r.getWhyNotAlternative()));

        if (!ExperimentControlMode.EDGE_MANUAL.name().equals(r.getControlMode())
                && !ExperimentControlMode.EDGE_NO_TWIN_GATE.name().equals(r.getControlMode())) {
            approval.tryAutoApprove(recId, selected.entity(), p);
        }
    }

    public void runReactiveThreshold(ExperimentControlModeService.Session session, LinkInfo target,
                                     double observedUtilization) {
        TopologyIndex t = topology.require();
        Recommendation r = new Recommendation();
        Instant now = Instant.now();
        r.setCreatedAt(now);
        r.setUpdatedAt(now);
        r.setStatus(RecommendationStatus.SIMULATING);
        r.setTargetLinkId(target.id());
        r.setMeasuredUtilization(observedUtilization);
        r.setPredictedUtilization(null);
        r.setCongestionRisk(null);
        r.setConfidence(null);
        r.setPredictionSource("REACTIVE_THRESHOLD");
        r.setControlMode(ExperimentControlMode.REACTIVE_THRESHOLD.name());
        r.setWorkloadProtocol("UDP");
        r.setApprovalMode("MANUAL");
        r = recs.save(r);

        List<Enforcement> active = enforcements.findByStatusIn(EnforcementStatus.ACTIVE);
        Set<String> classesWithAction = new HashSet<>();
        Map<String, List<String>> classPaths = new LinkedHashMap<>();
        for (TrafficClass trafficClass : t.trafficClasses()) {
            classPaths.put(trafficClass.id(), t.baselinePath(trafficClass));
        }
        for (Enforcement enforcement : active) {
            classesWithAction.add(enforcement.getTrafficClass());
            if (enforcement.getActionType() == ActionType.REROUTE) {
                List<String> path = json.readList(enforcement.getPathJson(), JsonCodec.STRING_LIST);
                if (!path.isEmpty()) {
                    classPaths.put(enforcement.getTrafficClass(), path);
                }
            }
        }
        Map<String, Double> demand = telemetry.latestGroupDemandMbps();
        List<CandidateAction> actions = generator.generate(r.getId(), t, target, classPaths, classesWithAction,
                demand, policies.get());
        CandidateAction reroute = actions.stream().filter(a -> a.type() == ActionType.REROUTE).findFirst().orElse(null);
        if (reroute == null || enforcements.existsByStatusIn(EnforcementStatus.IN_PROGRESS)) {
            finishNoAction(r, List.of(), policies.get());
            audit.record(AuditType.RECOMMENDATION_NO_ACTION, "SYSTEM:reactive-threshold", r.getId(), null,
                    "REACTIVE_THRESHOLD: no first reroute was safely available", null);
            return;
        }

        RecommendationCandidate candidate = new RecommendationCandidate();
        candidate.setRecommendationId(r.getId());
        candidate.setActionType(reroute.type());
        candidate.setTrafficClass(reroute.trafficClass().id());
        candidate.setDescription(JsonCodec.truncate(reroute.description(), 500));
        candidate.setPathJson(json.write(reroute.path()));
        candidate.setBaselinePathJson(json.write(reroute.baselinePath()));
        candidate.setFlowsJson(json.write(reroute.flows()));
        candidate.setMetersJson(json.write(reroute.meters()));
        candidate.setConfidence(null);
        candidate.setScore(0);
        candidate.setSimulated(false);
        candidate.setStatus(CandidateStatus.SELECTABLE);
        candidate.setNote("UNSIMULATED: first REROUTE candidate selected by reactive threshold mode.");
        candidate = cands.save(candidate);

        r.setSelectedCandidateId(candidate.getId());
        r.setWhySelected("REACTIVE_THRESHOLD: measured utilization exceeded the configured threshold for "
                + session.consecutiveSamples() + " consecutive samples; the first generated REROUTE candidate "
                + "was applied without forecasting or twin validation.");
        r.setStatus(RecommendationStatus.PENDING_APPROVAL);
        r.setExpiresAt(now.plus(Duration.ofMinutes(policies.get().getRecommendationTtlMinutes())));
        r.setUpdatedAt(Instant.now());
        recs.save(r);
        audit.record(AuditType.RECOMMENDATION_READY, "SYSTEM:reactive-threshold", r.getId(), null,
                "REACTIVE_THRESHOLD applied first generated REROUTE without forecast or twin simulation",
                Map.of("mode", session.controlMode().name(), "theta", session.theta(),
                        "consecutiveSamples", session.consecutiveSamples(), "observedUtilization", observedUtilization));
        approval.approve(r.getId(), candidate.getId(), "SYSTEM:reactive-threshold",
                "REACTIVE_THRESHOLD experiment mode", false);
    }

    private void finishNoAction(Recommendation r, List<Scored> scored, PolicyConfig p) {
        Recommendation fresh = recs.findById(r.getId()).orElse(r);
        fresh.setStatus(RecommendationStatus.NO_ACTION_RECOMMENDED);
        fresh.setWhySelected(JsonCodec.truncate(explanations.noAction(scored, p), 4000));
        fresh.setUpdatedAt(Instant.now());
        recs.save(fresh);
        audit.record(AuditType.RECOMMENDATION_NO_ACTION, "SYSTEM", r.getId(), null, fresh.getWhySelected(), null);
    }

    private void finishNoTwinAction(Recommendation r) {
        Recommendation fresh = recs.findById(r.getId()).orElse(r);
        fresh.setStatus(RecommendationStatus.NO_ACTION_RECOMMENDED);
        fresh.setWhySelected("EDGE_NO_TWIN_GATE: no eligible candidate was generated; no twin simulation was run.");
        fresh.setUpdatedAt(Instant.now());
        recs.save(fresh);
        audit.record(AuditType.RECOMMENDATION_NO_ACTION, "SYSTEM:experiment", r.getId(), null,
                fresh.getWhySelected(), Map.of("mode", ExperimentControlMode.EDGE_NO_TWIN_GATE.name()));
    }

    private static double pctOrZero(Double v) {
        return v == null ? 0 : v * 100;
    }
}
