package com.edgesdn.enforcement;

import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

public interface ExperimentMetricSampleRepository extends JpaRepository<ExperimentMetricSample, Long> {
    List<ExperimentMetricSample> findByOrderBySampledAtAscIdAsc();
}
