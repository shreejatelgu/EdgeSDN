package com.edgesdn.config;

import com.edgesdn.common.Exceptions.ConflictException;
import org.springframework.stereotype.Service;

import java.time.Instant;
import java.util.Optional;
import java.util.List;
import java.util.UUID;

@Service
public class ExperimentControlModeService {

    public record Session(String sessionId, ExperimentControlMode controlMode, double theta,
                          int consecutiveSamples, String scenario, List<String> protectedClassIds,
                          int repetitionIndex, long seed,
                          Instant startedAt) {
    }

    private volatile Session active;

    public synchronized Session activate(ExperimentControlMode controlMode, double theta,
                                         int consecutiveSamples, String scenario, List<String> protectedClassIds,
                                         int repetitionIndex, long seed) {
        if (active != null) {
            throw new ConflictException("RQ3 control mode " + active.controlMode() + " is already active");
        }
        active = new Session(UUID.randomUUID().toString(), controlMode, theta, consecutiveSamples,
                scenario, List.copyOf(protectedClassIds), repetitionIndex, seed, Instant.now());
        return active;
    }

    public synchronized Session deactivate() {
        if (active == null) {
            throw new ConflictException("No RQ3 control mode is active");
        }
        Session ended = active;
        active = null;
        return ended;
    }

    public Optional<Session> current() {
        return Optional.ofNullable(active);
    }
}
