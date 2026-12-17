package com.edgesdn.config;

import com.edgesdn.common.Exceptions.ConflictException;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;

class ExperimentControlModeServiceTest {

    @Test
    void noControlModeIsActiveByDefault() {
        ExperimentControlModeService service = new ExperimentControlModeService();

        assertFalse(service.current().isPresent());
    }

    @Test
    void sessionCannotBeSilentlyReplacedAndCanBeDeactivated() {
        ExperimentControlModeService service = new ExperimentControlModeService();
        ExperimentControlModeService.Session active = service.activate(
                ExperimentControlMode.NO_ACTION, 0.8, 5, "exam_surge", java.util.List.of("LAB"), 0, 7);

        assertEquals(active, service.current().orElseThrow());
        assertThrows(ConflictException.class, () -> service.activate(
                ExperimentControlMode.EDGE_AUTO, 0.8, 5, "exam_surge", java.util.List.of("LAB"), 1, 8));
        assertEquals(active, service.deactivate());
        assertFalse(service.current().isPresent());
    }
}
