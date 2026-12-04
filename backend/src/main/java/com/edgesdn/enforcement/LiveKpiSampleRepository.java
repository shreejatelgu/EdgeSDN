package com.edgesdn.enforcement;

import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

public interface LiveKpiSampleRepository extends JpaRepository<LiveKpiSample, Long> {
    List<LiveKpiSample> findByEnforcementIdOrderByOffsetSecAscIdAsc(Long enforcementId);
}
