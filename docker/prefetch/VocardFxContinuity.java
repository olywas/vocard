package vocard.prefetch;

import com.sedmelluq.discord.lavaplayer.filter.PcmFilterFactory;
import com.sedmelluq.discord.lavaplayer.filter.UniversalPcmAudioFilter;
import java.lang.ref.WeakReference;
import java.util.WeakHashMap;

/** Carries fixed DSP across filter rebuilds within one player's decoding pipelines. */
final class VocardFxContinuity {
    // The factory output belongs to the decoder and stays stable if native filters are rebuilt.
    private final WeakHashMap<UniversalPcmAudioFilter, WeakReference<VocardFxFilter>> previous = new WeakHashMap<>();
    private long generation;

    synchronized PcmFilterFactory wrap(PcmFilterFactory factory) {
        if (factory == null) {
            previous.clear();
            generation++;
            return null;
        }
        long current = generation;
        return (track, format, output) -> {
            var chain = factory.buildChain(track, format, output);
            VocardFxFilter effects = null;
            for (var stage : chain) {
                if (stage instanceof VocardFxFilter found) {
                    effects = found;
                    break;
                }
            }
            synchronized (this) {
                if (current == generation) {
                    var reference = previous.remove(output);
                    var prior = reference == null ? null : reference.get();
                    if (effects != null) {
                        effects.continueAfter(prior);
                        // The previous Lavaplayer chain stays alive until this rebuild returns.
                        previous.put(output, new WeakReference<>(effects));
                    }
                    if (prior != null) {
                        prior.releaseRetiredChains();
                    }
                }
            }
            return chain;
        };
    }
}
