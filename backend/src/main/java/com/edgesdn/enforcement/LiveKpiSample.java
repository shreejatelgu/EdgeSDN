package com.edgesdn.enforcement;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import jakarta.persistence.Index;
import jakarta.persistence.Table;
import lombok.Getter;
import lombok.NoArgsConstructor;
import lombok.Setter;

import java.time.Instant;

/** Append-only, timestamped live outcome collected before and after an enforcement. */
@Entity
@Table(name = "live_kpi_sample", indexes = {
        @Index(name = "idx_live_kpi_enforcement_offset", columnList = "enforcement_id,t_offset_sec")
})
@Getter
@Setter
@NoArgsConstructor
public class LiveKpiSample {
    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(name = "enforcement_id", nullable = false)
    private Long enforcementId;

    @Column(name = "experiment_id", length = 36)
    private String experimentId;

    @Column(name = "sample_phase", nullable = false, length = 24)
    private String samplePhase;

    @Column(name = "t_offset_sec", nullable = false)
    private long offsetSec;

    @Column(name = "target_link_util")
    private Double targetLinkUtil;

    @Column(name = "max_link_util")
    private Double maxLinkUtil;

    @Column(name = "avg_latency_ms")
    private Double avgLatencyMs;

    @Column(name = "loss_pct")
    private Double lossPct;

    @Column(name = "delivered_mbps")
    private Double deliveredMbps;

    @Column(name = "tcp_retransmissions")
    private Integer tcpRetransmissions;

    @Column(name = "workload_protocol", length = 8)
    private String workloadProtocol;

    @Column(name = "offered_mbps")
    private Double offeredMbps;

    @Column(name = "sampled_at", nullable = false)
    private Instant sampledAt;
}
