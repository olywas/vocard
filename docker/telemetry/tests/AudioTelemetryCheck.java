package vocard.telemetry;

import java.util.regex.Pattern;

/** A published window aggregates pacer status updates and resets counters at rotation. */
public final class AudioTelemetryCheck {
    private static void counter(String json, String name, int expected) {
        var field = Pattern.compile("\"" + name + "\"\\s*:\\s*(-?\\d+)").matcher(json);
        if (!field.find() || Integer.parseInt(field.group(1)) != expected) {
            throw new AssertionError(name + " expected " + expected + " in " + json);
        }
    }

    public static void main(String[] args) throws Exception {
        var sample = AudioTelemetry.Exporter.class.getDeclaredMethod("sample", long.class);
        sample.setAccessible(true);
        var status = AudioTelemetry.class.getMethod("pacerStatus", int.class, int.class, boolean.class);
        try (var exporter = new AudioTelemetry.Exporter()) {
            exporter.close();
            status.invoke(null, 30, 0, false);
            status.invoke(null, 21, 1, true);
            status.invoke(null, -1, -1, true);
            String first = (String) sample.invoke(exporter, System.nanoTime());
            counter(first, "pacer_sent", 51);
            counter(first, "pacer_send_errors", 1);
            counter(first, "pacer_fallbacks", 2);
            counter(first, "pacer_active", 1);

            status.invoke(null, 0, 0, true);
            String second = (String) sample.invoke(exporter, System.nanoTime());
            counter(second, "pacer_sent", 0);
            counter(second, "pacer_send_errors", 0);
            counter(second, "pacer_fallbacks", 1);
            counter(second, "pacer_active", 0);

            status.invoke(null, 0, 1, false);
            String third = (String) sample.invoke(exporter, System.nanoTime());
            counter(third, "pacer_sent", 0);
            counter(third, "pacer_send_errors", 1);
            counter(third, "pacer_fallbacks", 0);
            counter(third, "pacer_active", 1);
        }
    }
}
