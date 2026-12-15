package vocard.prefetch;

import com.sedmelluq.discord.lavaplayer.filter.FloatPcmAudioFilter;
import java.util.Arrays;

/**
 * For a linked reduction of speed and pitch (e.g. Vaporwave), one continuous
 * sampling clock suffices. No time stretching or SoundTouch mode change at 1x.
 * The 16-tap windowed sinc needs 8 future samples at 48 kHz, not another frame.
 */
final class VocardVarispeed implements FloatPcmAudioFilter {
    private static final int RADIUS = 8;
    private static final int TAPS = RADIUS * 2;
    private static final int PHASES = 512;
    private static final float[][] KERNEL = kernel();
    private final float[][] history;
    private final float[][] result;
    private int index;
    private int pending;
    private double fraction;
    private double speed = 1;
    private double step;
    private int ramp;
    private FloatPcmAudioFilter downstream;

    VocardVarispeed(int channels) {
        history = new float[channels][TAPS];
        result = new float[channels][1024];
    }

    void route(FloatPcmAudioFilter downstream) { this.downstream = downstream; }
    double speed() { return speed; }

    void setSpeed(double value, int samples) {
        if (value < 0.5 || value > 1 || !Double.isFinite(value)) throw new IllegalArgumentException("speed");
        ramp = samples;
        step = samples == 0 ? 0 : (value - speed) / samples;
        if (samples == 0) speed = value;
    }

    @Override public void process(float[][] input, int offset, int length) throws InterruptedException {
        int count = 0;
        for (int i = 0; i < length; i++) {
            for (int c = 0; c < history.length; c++) {
                float value = input == null ? 0 : input[c][offset + i];
                if (pending == 0) Arrays.fill(history[c], value);
                history[c][index] = value;
            }
            index = (index + 1) & (TAPS - 1);
            if (pending < RADIUS) {
                pending++;
                continue;
            }
            if (ramp > 0) {
                speed += step;
                ramp--;
            }
            while (fraction < 1) {
                float[] weights = KERNEL[(int) Math.round(fraction * PHASES)];
                for (int c = 0; c < history.length; c++) {
                    float sample = 0;
                    for (int k = 0; k < TAPS; k++)
                        sample += weights[k] * history[c][(index + k) & (TAPS - 1)];
                    result[c][count] = sample;
                }
                if (++count == result[0].length) {
                    downstream.process(result, 0, count);
                    count = 0;
                }
                fraction += speed;
            }
            fraction--;
        }
        if (count > 0) downstream.process(result, 0, count);
    }

    @Override public void flush() throws InterruptedException {
        if (pending > 0) process(null, 0, RADIUS);
        seekPerformed(0, 0);
    }

    @Override public void seekPerformed(long requested, long provided) {
        index = pending = 0;
        fraction = 0;
    }

    @Override public void close() {}

    private static float[][] kernel() {
        var table = new float[PHASES + 1][TAPS];
        for (int phase = 0; phase <= PHASES; phase++) {
            double sum = 0;
            for (int tap = 0; tap < TAPS; tap++) {
                double x = tap - RADIUS + 1 - phase / (double) PHASES;
                double weight = sinc(x) * sinc(x / RADIUS);
                table[phase][tap] = (float) weight;
                sum += weight;
            }
            for (int tap = 0; tap < TAPS; tap++) table[phase][tap] /= (float) sum;
        }
        return table;
    }

    private static double sinc(double x) {
        return x == 0 ? 1 : Math.sin(Math.PI * x) / (Math.PI * x);
    }
}
