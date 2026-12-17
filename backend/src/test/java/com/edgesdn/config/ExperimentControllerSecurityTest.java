package com.edgesdn.config;

import com.edgesdn.enforcement.ExperimentController;
import com.edgesdn.enforcement.ExperimentMetricRecorder;
import com.edgesdn.enforcement.TwinVsLiveExportService;
import com.edgesdn.recommendation.RecommendationService;
import org.springframework.http.MediaType;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.annotation.Import;
import org.springframework.test.web.servlet.MockMvc;

import java.time.Instant;
import java.util.List;

import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.httpBasic;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@WebMvcTest(ExperimentController.class)
@EnableConfigurationProperties(EdgeProperties.class)
@Import(SecurityConfig.class)
class ExperimentControllerSecurityTest {

    @Autowired
    private MockMvc mockMvc;

    @MockBean
    private ExperimentModeGuard guard;

    @MockBean
    private TwinVsLiveExportService export;

    @MockBean
    private RecommendationService recommendations;

    @MockBean
    private ExperimentControlModeService controlModes;

    @MockBean
    private ExperimentMetricRecorder metricRecorder;

    @Test
    void viewerGetsForbiddenFromExperimentEndpoint() throws Exception {
        mockMvc.perform(get("/api/experiments/status")
                        .with(httpBasic("viewer", "viewer123")))
                .andExpect(status().isForbidden());
    }

    @Test
    void viewerCannotActivateControlMode() throws Exception {
        mockMvc.perform(post("/api/experiments/control-mode")
                        .with(httpBasic("viewer", "viewer123"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"controlMode\":\"NO_ACTION\",\"scenario\":\"exam_surge\"}"))
                .andExpect(status().isForbidden());
    }

    @Test
    void adminModeActivationAuditsTheRequestedMode() throws Exception {
        when(controlModes.activate(eq(ExperimentControlMode.NO_ACTION), eq(0.8), eq(5),
                eq("exam_surge"), eq(List.of("LAB")), eq(0), eq(7L)))
                .thenReturn(new ExperimentControlModeService.Session("session", ExperimentControlMode.NO_ACTION,
                        0.8, 5, "exam_surge", List.of("LAB"), 0, 7L, Instant.now()));

        mockMvc.perform(post("/api/experiments/control-mode")
                        .with(httpBasic("admin", "admin123"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"controlMode\":\"NO_ACTION\",\"scenario\":\"exam_surge\","
                                + "\"protectedClassIds\":[\"LAB\"],\"repetitionIndex\":0,\"seed\":7}"))
                .andExpect(status().isOk());

        verify(guard).requireEnabled("RQ3_CONTROL_MODE_NO_ACTION", "admin");
    }
}
