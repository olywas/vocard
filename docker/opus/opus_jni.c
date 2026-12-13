#include <jni.h>
#include <opus.h>
#include <stdint.h>
#include <stdlib.h>

typedef struct {
    OpusEncoder *codec;
    int channels;
} EncoderState;

typedef struct {
    OpusDecoder *codec;
    int channels;
} DecoderState;

static void *direct_buffer(JNIEnv *env, jobject buffer, jlong elements) {
    if (buffer == NULL || elements < 0 || (*env)->GetDirectBufferCapacity(env, buffer) < elements) {
        return NULL;
    }

    return (*env)->GetDirectBufferAddress(env, buffer);
}

JNIEXPORT jstring JNICALL
Java_com_sedmelluq_discord_lavaplayer_natives_opus_VocardOpusLibrary_version(JNIEnv *env, jclass type) {
    (void)type;
    return (*env)->NewStringUTF(env, opus_get_version_string());
}

JNIEXPORT jlong JNICALL
Java_com_sedmelluq_discord_lavaplayer_natives_opus_VocardOpusLibrary_createEncoder(
        JNIEnv *env, jclass type, jint sample_rate, jint channels, jint application, jint quality) {
    (void)env;
    (void)type;
    EncoderState *state = malloc(sizeof(*state));
    if (state == NULL) {
        return 0;
    }

    state->codec = opus_encoder_create(sample_rate, channels, application, NULL);
    if (state->codec == NULL) {
        free(state);
        return 0;
    }

    // Lavaplayer retains the default complexity if libopus rejects the supplied value.
    (void)opus_encoder_ctl(state->codec, OPUS_SET_COMPLEXITY(quality));
    state->channels = channels;
    return (jlong)(intptr_t)state;
}

JNIEXPORT void JNICALL
Java_com_sedmelluq_discord_lavaplayer_natives_opus_VocardOpusLibrary_destroyEncoder(
        JNIEnv *env, jclass type, jlong instance) {
    (void)env;
    (void)type;
    EncoderState *state = (EncoderState *)(intptr_t)instance;
    if (state != NULL) {
        opus_encoder_destroy(state->codec);
        free(state);
    }
}

JNIEXPORT jint JNICALL
Java_com_sedmelluq_discord_lavaplayer_natives_opus_VocardOpusLibrary_encode(
        JNIEnv *env, jclass type, jlong instance, jobject input, jint frame_size, jobject output, jint output_length) {
    (void)type;
    EncoderState *state = (EncoderState *)(intptr_t)instance;
    if (state == NULL) {
        return 0;
    }

    const opus_int16 *pcm = direct_buffer(env, input, (jlong)frame_size * state->channels);
    unsigned char *packet = direct_buffer(env, output, output_length);
    if (pcm == NULL || packet == NULL || (uintptr_t)pcm % _Alignof(opus_int16) != 0) {
        return OPUS_BAD_ARG;
    }

    return opus_encode(state->codec, pcm, frame_size, packet, output_length);
}

JNIEXPORT jlong JNICALL
Java_com_sedmelluq_discord_lavaplayer_natives_opus_VocardOpusLibrary_createDecoder(
        JNIEnv *env, jclass type, jint sample_rate, jint channels) {
    (void)env;
    (void)type;
    DecoderState *state = malloc(sizeof(*state));
    if (state == NULL) {
        return 0;
    }

    state->codec = opus_decoder_create(sample_rate, channels, NULL);
    if (state->codec == NULL) {
        free(state);
        return 0;
    }

    state->channels = channels;
    return (jlong)(intptr_t)state;
}

JNIEXPORT void JNICALL
Java_com_sedmelluq_discord_lavaplayer_natives_opus_VocardOpusLibrary_destroyDecoder(
        JNIEnv *env, jclass type, jlong instance) {
    (void)env;
    (void)type;
    DecoderState *state = (DecoderState *)(intptr_t)instance;
    if (state != NULL) {
        opus_decoder_destroy(state->codec);
        free(state);
    }
}

JNIEXPORT jint JNICALL
Java_com_sedmelluq_discord_lavaplayer_natives_opus_VocardOpusLibrary_decode(
        JNIEnv *env, jclass type, jlong instance, jobject input, jint input_length, jobject output, jint frame_size) {
    (void)type;
    DecoderState *state = (DecoderState *)(intptr_t)instance;
    if (state == NULL) {
        return 0;
    }

    const unsigned char *packet = direct_buffer(env, input, input_length);
    opus_int16 *pcm = direct_buffer(env, output, (jlong)frame_size * state->channels);
    if (packet == NULL || pcm == NULL || (uintptr_t)pcm % _Alignof(opus_int16) != 0) {
        return OPUS_BAD_ARG;
    }

    return opus_decode(state->codec, packet, input_length, pcm, frame_size, 0);
}
