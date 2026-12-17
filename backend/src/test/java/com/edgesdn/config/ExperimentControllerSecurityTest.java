package com.edgesdn.config;

import com.edgesdn.enforcement.ExperimentController;
import com.edgesdn.enforcement.TwinVsLiveExportService;
import com.edgesdn.recommendation.RecommendationService;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.annotation.Import;
import org.springframework.test.web.servlet.MockMvc;

import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.httpBasic;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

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

    @Test
    void viewerGetsForbiddenFromExperimentEndpoint() throws Exception {
        mockMvc.perform(get("/api/experiments/status")
                        .with(httpBasic("viewer", "viewer123")))
                .andExpect(status().isForbidden());
    }
}
