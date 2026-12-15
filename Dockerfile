# Linux amd64 with the libopus 1.6.1 JNI bindings.
FROM mongo:8@sha256:cfdf8c0faa29e1c50bc05925ce0851a5f358c43fe0ae352f605e6c17b1969b7b AS mongo
FROM ghcr.io/lavalink-devs/lavalink:4.3.0@sha256:8fa81eeb4d7599536a4dfc2a4f1faab1b963280f63ae8c96805bc48672a85a8d AS audio
FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS python

# Override only the SoundCloud reader in the pinned Spring Boot distribution.
FROM eclipse-temurin:17-jdk-jammy@sha256:8fa8154a51eb54bcc7d2579576ed1003beeb81e1efd6b9b2e2bee92d3e42ece3 AS soundcloud
WORKDIR /build
COPY --from=audio /opt/Lavalink/Lavalink.jar .
RUN jar xf Lavalink.jar BOOT-INF/lib && test -f BOOT-INF/lib/lavaplayer-2.2.7.jar
COPY docker/soundcloud/ src/
COPY tests/SoundCloudCheck.java .
RUN javac --release 17 -cp 'BOOT-INF/lib/*' -d BOOT-INF/classes src/*.java && \
    javac --release 17 -cp 'BOOT-INF/classes:BOOT-INF/lib/*' -d check SoundCloudCheck.java && \
    java -ea -cp 'check:BOOT-INF/classes:BOOT-INF/lib/*' com.sedmelluq.discord.lavaplayer.source.soundcloud.SoundCloudCheck && \
    jar uf Lavalink.jar BOOT-INF/classes
COPY docker/telemetry/ telemetry/
RUN javac --release 17 -cp 'BOOT-INF/lib/*' -d telemetry-tool telemetry/PatchAudioTelemetry.java && \
    java -cp 'telemetry-tool:BOOT-INF/lib/*' PatchAudioTelemetry Lavalink.jar BOOT-INF/lib/lavaplayer-2.2.7.jar BOOT-INF/classes && \
    javac --release 17 -cp 'BOOT-INF/lib/*' -d BOOT-INF/classes telemetry/AudioTelemetry.java telemetry/NativeOpusTelemetry.java && \
    jar uf Lavalink.jar BOOT-INF/classes
COPY docker/prefetch/ prefetch/
RUN javac --release 17 -cp 'BOOT-INF/classes:BOOT-INF/lib/*' -d plugin prefetch/*.java && \
    jar --create --file vocard-prefetch.jar -C plugin . -C prefetch lavalink-plugins && \
    javac --release 17 -cp 'vocard-prefetch.jar:BOOT-INF/lib/*' -d check prefetch/tests/*.java && \
    java -ea -cp 'check:vocard-prefetch.jar:BOOT-INF/lib/*' vocard.prefetch.VocardFxCheck && \
    java -ea -cp 'check:vocard-prefetch.jar:BOOT-INF/classes:BOOT-INF/lib/*' vocard.prefetch.VocardScratchCheck && \
    java -ea -cp 'check:vocard-prefetch.jar:BOOT-INF/classes:BOOT-INF/lib/*' vocard.prefetch.VocardLiveCheck && \
    java -ea -cp 'check:vocard-prefetch.jar:BOOT-INF/classes:BOOT-INF/lib/*' vocard.prefetch.VocardShadowCheck && \
    java -ea -cp 'check:vocard-prefetch.jar:BOOT-INF/classes:BOOT-INF/lib/*' vocard.prefetch.VocardCrossfadeCheck

# Only the build stage needs a compiler. Keep CPU feature dispatch portable.
FROM buildpack-deps:bookworm@sha256:a6dc188ea7bceef80df11e8a750580c5cc9f4a9a05fa343365b26d8b48109eb3 AS opus-build
WORKDIR /build
RUN curl --fail --silent --show-error --location --retry 4 --max-time 120 \
      https://downloads.xiph.org/releases/opus/opus-1.6.1.tar.gz -o opus.tar.gz && \
    echo '6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1  opus.tar.gz' | sha256sum --check && \
    tar -xzf opus.tar.gz --strip-components=1 && \
    CFLAGS='-O3 -fPIC' ./configure --disable-shared --enable-static --disable-extra-programs --disable-doc && \
    make -s -j4 libopus.la
COPY --from=soundcloud /opt/java/openjdk/include/ /jdk/
COPY docker/opus/opus_jni.c .
RUN gcc -std=c11 -O2 -Wall -Wextra -Werror -fPIC -fvisibility=hidden -I/jdk -I/jdk/linux -Iinclude \
      -shared -Wl,--exclude-libs,ALL,-z,defs,-z,relro,-z,now -o libvocard-opus.so opus_jni.c .libs/libopus.a -lm

FROM buildpack-deps:bookworm@sha256:a6dc188ea7bceef80df11e8a750580c5cc9f4a9a05fa343365b26d8b48109eb3 AS pacer-build
WORKDIR /build
COPY docker/udp/pacer.c .
RUN gcc -std=c11 -O2 -Wall -Wextra -Werror -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
      -Wl,-z,relro,-z,now -o vocard-udp pacer.c

FROM soundcloud AS patched
COPY --from=pacer-build /build/vocard-udp /opt/Lavalink/vocard-udp
COPY docker/udp/*.java udp/
RUN javac --release 17 -cp 'BOOT-INF/classes:BOOT-INF/lib/*' -d BOOT-INF/classes udp/VocardSender.java && \
    javac --release 17 -cp 'BOOT-INF/classes:BOOT-INF/lib/*' -d check udp/SenderCheck.java telemetry/tests/*.java && \
    java -ea -cp 'check:BOOT-INF/classes:BOOT-INF/lib/*' vocard.telemetry.AudioTelemetryCheck && \
    java -ea -cp 'check:BOOT-INF/classes:BOOT-INF/lib/*' vocard.telemetry.KoeSilenceCheck && \
    java -ea -cp 'check:BOOT-INF/classes:BOOT-INF/lib/*' vocard.telemetry.LavaplayerSeekCheck && \
    java -ea -cp 'check:BOOT-INF/classes:BOOT-INF/lib/*' vocard.udp.SenderCheck
COPY --from=opus-build /build/libvocard-opus.so /opt/Lavalink/libvocard-opus.so
COPY docker/opus/*.java opus/
COPY tests/OpusCheck.java .
RUN javac --release 17 -cp 'BOOT-INF/classes:BOOT-INF/lib/*' -d BOOT-INF/classes opus/*.java && \
    javac --release 17 -cp 'BOOT-INF/classes:BOOT-INF/lib/*' -d check OpusCheck.java && \
    java -ea -cp 'check:BOOT-INF/classes:BOOT-INF/lib/*' com.sedmelluq.discord.lavaplayer.natives.opus.OpusCheck && \
    java -ea -cp 'check:BOOT-INF/classes:BOOT-INF/lib/*' com.sedmelluq.discord.lavaplayer.natives.opus.OpusCheck connector-first && \
    jar uf Lavalink.jar BOOT-INF/classes

FROM python AS web
WORKDIR /build
COPY docker/dashboard_assets.py .
RUN python dashboard_assets.py

FROM python AS deps
COPY src/bot/requirements.lock /tmp/bot.lock
COPY src/dashboard/requirements.lock /tmp/dashboard.lock
RUN for name in bot dashboard; do \
      python -m pip install --no-cache-dir --disable-pip-version-check --require-hashes --no-deps \
        --target /opt/$name-deps -r /tmp/$name.lock && \
      PYTHONPATH=/opt/$name-deps python -m pip check || exit 1; \
    done

FROM python AS base
ENV JAVA_HOME=/opt/java/openjdk PATH="/opt/java/openjdk/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp PYTHONPATH=/opt/bot-deps
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      libcurl4t64 libatomic1 nginx-light tini \
    && rm -rf /var/lib/apt/lists/* && python -m pip uninstall -y pip
COPY --from=mongo /usr/bin/mongod /usr/local/bin/mongod
COPY --from=mongo /usr/share/doc/mongodb-org-server /usr/share/doc/mongodb-org-server/
COPY --from=audio /opt/java/openjdk /opt/java/openjdk
COPY --from=patched /build/Lavalink.jar /opt/Lavalink/Lavalink.jar
COPY --from=patched /opt/Lavalink/libvocard-opus.so /opt/Lavalink/
COPY --from=patched /opt/Lavalink/vocard-udp /opt/Lavalink/vocard-udp
COPY --from=opus-build /build/COPYING /usr/share/doc/libvocard-opus/COPYING
COPY --from=deps /opt /opt
RUN install -d -o 568 -g 568 -m 0700 /config /opt/Lavalink/plugins /run/vocard-link /tmp/vocard-audio /tmp/vocard-jvm \
    && java -version && ldd /usr/local/bin/mongod | grep -q libc.so
COPY --from=soundcloud --chown=568:568 /build/vocard-prefetch.jar /opt/Lavalink/plugins/

FROM python AS sources
WORKDIR /source
COPY . .
RUN python -m zipfile -c /source.zip .

FROM base
WORKDIR /opt/runtime
COPY docker/application.yml /opt/Lavalink/application.yml
COPY docker/nginx.conf /etc/nginx/nginx.conf
COPY docker/nginx-ipc.conf /etc/nginx/vocard-ipc/nginx-ipc.conf
COPY src/bot /opt/bot/
COPY docker/bot.config.json /opt/bot/settings.json
COPY src/dashboard /opt/dashboard/
COPY src/bot/audio_report.py /opt/dashboard/audio_report.py
COPY src/bot/audio_live.py /opt/dashboard/audio_live.py
COPY --from=web /build/static/vendor /opt/dashboard/static/vendor
COPY docker/dashboard.config.json /opt/dashboard/settings.json
RUN PYTHONPATH=/opt/dashboard-deps /opt/dashboard-deps/bin/pybabel compile -d /opt/dashboard/translations \
    && install -d -o 568 -g 568 /opt/dashboard/static/css /opt/dashboard/static/js
COPY --from=sources /source.zip /srv/source.zip
COPY docker/cipher.py docker/run.py ./
USER 568:568
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=10s --start-period=180s --retries=3 \
    CMD ["python", "run.py", "health"]
ENTRYPOINT ["/usr/bin/tini","--","python","run.py"]
