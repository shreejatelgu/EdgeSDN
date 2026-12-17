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

@Entity
@Table(name = "experiment_metric_sample", indexes = {
        @Index(name = "idx_rq3_metric_session_time", columnList = "session_id,sampled_at")
})
@Getter
@Setter
@NoArgsConstructor
public class ExperimentMetricSample {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(name = "session_id", nullable = false, length = 36)
    private String sessionId;

    @Column(name = "control_mode", nullable = false, length = 40)
    private String controlMode;

    @Column(nullable = false, length = 80)
    private String scenario;

    @Column(name = "repetition_index", nullable = false)
    private int repetitionIndex;

    @Column(nullable = false)
    private long seed;

    @Column(name = "sampled_at", nullable = false)
    private Instant sampledAt;

    @Column(name = "link_id", length = 80)
    private String linkId;

    private Double utilization;
    private Double throughputMbps;
    private Double latencyP50Ms;
    private Double latencyP95Ms;
    private Double latencyP99Ms;
    private Double lossPct;

    @Column(name = "event_marker", length = 80)
    private String eventMarker;
}
