# Budowanie i wydawanie

Kod bota znajduje się w `src/bot`, a panelu w `src/dashboard`. Zmiany wprowadzaj w źródłach JS, SCSS i katalogach tłumaczeń. Nginx i konfiguracja usług są w `docker/`. Katalog `deploy/docker/` zawiera [jeden plik Compose](../deploy/docker/compose.truenas.latest.yaml) i [wzór prywatnych ustawień](../deploy/docker/vocard.env.example). Aplikacja działa na Linux/amd64. MongoDB wymaga procesora z AVX.

## Testy lokalne

Docker pobiera pliki interfejsu przy budowie. `docker/dashboard_assets.py` sprawdza sumy SHA-512 archiwów z rejestru npm i kopiuje wskazane pliki bez uruchamiania skryptów pakietów. Przy uruchomieniu panelu poza Dockerem wykonaj `python ../../docker/dashboard_assets.py` z katalogu `src/dashboard`. Ustaw `VOCARD_RELEASE` na numer wydania, gdy udostępniasz panel poza środowiskiem testowym. Zmiana numeru odświeża odnośniki do skryptów i stylów w przeglądarce.

W czystej kopii repozytorium z Dockerem, Compose, Node.js i powłoką POSIX uruchom poniższe polecenia. Nie wkładaj do katalogu roboczego plików wdrożenia.

```sh
node tests/release.cjs
node tests/check-render.cjs
node tests/check-session.cjs
docker build --platform linux/amd64 -t vocard:latest .
sh tests/verify.sh vocard:latest
```

Ostatni test uruchamia kontener i wolumen jednorazowy. Używa rzeczywistych usług i wyszukiwania. Odpowiedzi Discorda, użytkowników na kanale i start dźwięku symuluje za pomocą skryptów zamontowanych wyłącznie na czas testu. Wymaga dostępu do GHCR, repozytoriów pluginów i YouTube. Nie używa prywatnych kont.

Po wdrożeniu sprawdź zewnętrzne HTTPS, OAuth, odmowę dla osoby spoza serwera, wspólną kolejkę i słyszalny dźwięk na dwóch kontach. Sprawdź również logowanie po odtworzeniu kontenera i kopię zapasową.

## Publikacja

[GitHub Actions](../.github/workflows/image.yml) buduje obraz i wykonuje testy. Pull request nie publikuje obrazu. Po pomyślnym przebiegu na `main` do GitHub Container Registry trafia obraz z tagiem SHA, a bieżący commit dostaje także `latest`. Publikacja korzysta z tymczasowego tokenu GitHub Actions, bez kluczy administratora serwera Discord.

Własny fork publikuje do `ghcr.io/właściciel/repozytorium`. Zmień w pliku YAML nazwę obrazu na swoją, małymi literami. Przy pierwszym wydaniu sprawdź [widoczność pakietu](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility). Publiczny kod i publiczny obraz mają odrębne ustawienia.

## Co zachować przy zmianach

- Wtyczkę [vocard-prefetch](../docker/prefetch) kompiluje ten sam JDK 17 co czytnik SoundCloud. Wymaga API Lavalink 4.3.0 i klas wykonawczych Lavaplayer 2.2.7. Po zmianie wersji sprawdź start bez przygotowania, naturalny koniec i przejęcie, inny utwór, pauzę, zmianę głośności, przewijanie, filtr, błąd źródła i wygaśnięcie. Wtyczka przyjmuje wyłącznie lokalne, autoryzowane żądania istniejącego odtwarzacza. Ma miejsce na jedną pozycję. Wymaga 10 ramek w ciągu około 5 sekund i wygasza przygotowanie po 20 sekundach. Nie wystawiaj portu Lavalinka na zewnątrz.
- Diagnostyka odczytuje ten sam filtrowany raport co narzędzie konsolowe. Obie trasy HTTP wymagają ważnej sesji i potwierdzonych uprawnień do zarządzania serwerem. Testuj także utratę roli i awarię Discorda. Skrypt Chart.js pochodzi z przypiętej paczki npm, po zmianie wersji sprawdź sumę archiwum i SRI w szablonie.
- Dostarczaj źródła panelu wraz z instrukcjami odtworzenia obrazu. Reguły `.dockerignore` kontrolują też wejście do `/source.zip`. Nowe pliki wymagane do budowania trzeba włączyć jawnie.
- Zależności Pythona mają przypięte sumy w obu plikach `requirements.lock`. Sprawdzaj źródła, wersje i sumy przed aktualizacją.
- Dla nowego wydania modułu YouTube zweryfikuj źródłowy obraz amd64 i zaktualizuj w `docker/cipher.py` sumy SHA-256 oraz rozmiary skompresowanej warstwy i pliku `app/server`.
- Etap `soundcloud` kompiluje czytnik HLS AAC z [docker/soundcloud](../docker/soundcloud) dla Lavaplayer 2.2.7 i dodaje klasy do `BOOT-INF/classes` w Lavalinku 4.3.0. Zmiana wersji wymaga porównania klas z upstreamem. Usuń lokalne nadpisanie, gdy upstream obsłuży te formaty. Test [SoundCloudCheck](../tests/SoundCloudCheck.java) sprawdza wybór formatów i adresy CDN podczas budowania. Osobno sprawdź odtwarzanie publicznego MP3 oraz AAC przez kilka segmentów i po przewinięciu.
- Nie publikuj kopii bazy, danych OAuth, pliku `vocard.env` ani logów. Konfigurację sprawdzaj przez `docker compose config --quiet`, ponieważ pełny wynik może zawierać sekrety.
- Używaj pojedynczej repliki. Nadzorca zatrzymuje procesy, kiedy jeden z nich zakończy się nieoczekiwanie. Docker może wtedy uruchomić całą usługę ponownie. Sam stan `unhealthy` nie gwarantuje restartu.
