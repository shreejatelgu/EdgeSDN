package com.edgesdn.recommendation;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.EnumType;
import jakarta.persistence.Enumerated;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import jakarta.persistence.Index;
import jakarta.persistence.Table;
import lombok.Getter;
import lombok.NoArgsConstructor;
import lombok.Setter;

import java.time.Instant;

@Entity
@Table(name = "recommendation", indexes = {
        @Index(name = "idx_rec_status", columnList = "status"),
        @Index(name = "idx_rec_link", columnList = "target_link_id")
})
@Getter
@Setter
@NoArgsConstructor
public class Recommendation {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    private Instant createdAt;
    private Instant updatedAt;

    @Enumerated(EnumType.STRING)
    @Column(name = "status", nullable = false, length = 30)
    private RecommendationStatus status;

    // ---- prediction that triggered it
    @Column(name = "target_link_id", nullable = false, length = 64)
    private String targetLinkId;
    private int horizonMinutes;
    private Double predictedUtilization;
    private Double congestionRisk;
    private Double confidence;
    @Column(name = "measured_utilization")
    private Double measuredUtilization;
    @Column(length = 80)
    private String predictionSource;
    @Column(length = 40)
    private String predictionRunId;
    @Column(name = "control_mode", length = 40)
    private String controlMode;
    @Column(name = "workload_protocol", length = 8)
    private String workloadProtocol;
    @Column(name = "workload_parallel_streams")
    private Integer workloadParallelStreams;
    @Column(name = "workload_window_size", length = 8)
    private String workloadWindowSize;
    @Column(length = 4000)
    private String factualExplanation;
    @Column(length = 8000)
    private String predictionFactorsJson;
    @Column(length = 4000)
    private String predictionCounterfactualsJson;

    // ---- twin + scoring outcome
    @Column(length = 20000)
    private String baselineKpiJson;
    @Column(length = 4000)
    private String classDemandJson;
    @Column(length = 1000)
    private String weightsJson;
    private Long selectedCandidateId;
    private Long alternativeCandidateId;
    @Column(length = 4000)
    private String whySelected;
    @Column(length = 4000)
    private String whyNotAlternative;
    @Column(length = 4000)
    private String counterfactual;
    @Column(length = 4000)
    private String humanImpact;

    // ---- decision
    @Column(length = 30)
    private String approvalMode;
    @Column(length = 1000)
    private String autoApprovalNote;
    private Instant expiresAt;
    @Column(length = 100)
    private String decidedBy;
    private Instant decidedAt;
    @Column(length = 1000)
    private String decisionComment;
    private Long approvedCandidateId;
    @Column(name = "experiment_replay_count", nullable = false)
    private int experimentReplayCount;

    // ---- enforcement
    private Long enforcementId;
    @Column(length = 2000)
    private String failureReason;
}
