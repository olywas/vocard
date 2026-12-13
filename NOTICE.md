# Pochodzenie kodu i licencje

Obraz zawiera lokalne kopie zasobów panelu. Wersje i sumy kontrolne określa [skrypt budowania](docker/dashboard_assets.py). Biblioteki [jQuery](https://github.com/jquery/jquery), [SortableJS](https://github.com/SortableJS/Sortable), [jquery-sortablejs](https://github.com/SortableJS/jquery-sortablejs) i [Color Thief](https://github.com/lokesh/color-thief) korzystają z licencji MIT. [Font Awesome Free](https://fontawesome.com/license/free) używa CC BY 4.0, SIL OFL i MIT. [Roboto](https://fontsource.org/fonts/roboto) korzysta z SIL OFL, a [Material Symbols](https://github.com/marella/material-symbols) z Apache 2.0. Nazwa rodziny Roboto w CSS jest dopasowana do stylów panelu.

Fork rozwija dwa niezależne projekty. Zmiany z 13 grudnia 2026 opisuje [historia wydania](CHANGELOG.md).

| Składnik | Źródło i warunki |
|---|---|
| Bot w `src/bot` | [ChocoMeow/Vocard 2.7.3](https://github.com/ChocoMeow/Vocard/tree/9447b0a41075f53959ad0022d64808abc78732b3), [MIT](src/bot/LICENSE). Zachowano informacje o autorach. |
| Panel w `src/dashboard` | [ChocoMeow/Vocard-Dashboard](https://github.com/ChocoMeow/Vocard-Dashboard/tree/938be0d767fa73b8e146cfc7e0196fd7d710ab45), [GNU AGPLv3](src/dashboard/LICENSE). Zmieniono m.in. uwierzytelnianie, sesje, szablony, lokalizację, wyszukiwanie i sposób uruchamiania. |
| Nowe pliki uruchomieniowe, testy i dokumentacja forka | [GNU AGPLv3](LICENSE). Licencje poszczególnych składników i zachowane informacje o prawach autorskich pozostają w mocy. |

Panel udostępnia kod bieżącej wersji w `/source.zip`. Archiwum zawiera źródła, pliki budowania i licencje. Powstaje podczas budowania obrazu, przed podłączeniem prywatnego katalogu danych. Zachowaj dostęp do odpowiadających źródeł i opisuj własne zmiany przy dalszej dystrybucji.

## Oprogramowanie towarzyszące

Panel wykorzystuje [Chart.js 4.6.3](https://github.com/chartjs/Chart.js) na licencji MIT. Skrypt i plik `LICENSE.md` znajdują się w katalogu `static/vendor/chart.js` w obrazie.

Oddzielne procesy i narzędzia podlegają własnym licencjom. Identyfikatory obrazów bazowych zapisano w [Dockerfile](Dockerfile), wersje i sumy pakietów Pythona w [liście bota](src/bot/requirements.lock) i [liście panelu](src/dashboard/requirements.lock).

- [MongoDB Community Server 8.3.18](https://github.com/mongodb/mongo/tree/a54b13a295381f761425b429e801ea24a4a0df66) jest osobnym serwerem bazy danych na [SSPL](https://www.mongodb.com/legal/licensing/server-side-public-license). [Źródła](https://github.com/mongodb/mongo/archive/a54b13a295381f761425b429e801ea24a4a0df66.tar.gz) odpowiadają wersji binarnej. Baza jest dostępna tylko wewnątrz kontenera.
- [Lavalink](https://github.com/lavalink-devs/Lavalink/tree/4.3.0) działa na [Eclipse Temurin](https://adoptium.net/temurin/). Konfiguracja [application.yml](docker/application.yml) wskazuje pluginy [YouTube](https://github.com/lavalink-devs/youtube-source), [LavaSrc](https://github.com/topi314/LavaSrc) i [LavaLyrics](https://github.com/topi314/LavaLyrics).
- Przy pierwszym starcie aplikacja pobiera plik wykonywalny [kikkia/yt-cipher](https://github.com/kikkia/yt-cipher/tree/7f1b4df8720bbc36cc30117bef0abe2cf74b4403) z publicznego obrazu autora w GHCR. [Instalator](docker/cipher.py) sprawdza rozmiar i sumy SHA-256. Obraz forka nie redystrybuuje tego pliku.
- Obraz korzysta z [Pythona](https://www.python.org/), [Debiana](https://www.debian.org/), [nginx](https://nginx.org/) i [Tini](https://github.com/krallin/tini). Informacje o pakietach systemowych znajdziesz w `/usr/share/doc`, o środowisku Java w `/opt/java/openjdk/legal`.

W [docker/soundcloud](docker/soundcloud) znajdują się zmodyfikowane klasy czytnika [Lavaplayer 2.2.7](https://github.com/lavalink-devs/lavaplayer/tree/2.2.7/main/src/main/java/com/sedmelluq/discord/lavaplayer/source/soundcloud) oraz dekoder segmentów AAC. Zachowano [licencję Apache 2.0](docker/soundcloud/LICENSE). Przy obsłudze playlist i fragmentów MP4 wykorzystano wskazówki z [dyskusji i przykładu Michaltyk2 w zgłoszeniu 204](https://github.com/lavalink-devs/lavaplayer/issues/204#issuecomment-6726610271).

Wersja beta zawiera [libopus 1.6.1](https://downloads.xiph.org/releases/opus/opus-1.6.1.tar.gz) w osobnym module JNI. Obraz zawiera licencję i informacje o autorach z archiwum w `/usr/share/doc/libvocard-opus/COPYING`. Klasy w [docker/opus](docker/opus) zastępują wyłącznie powiązania Opus z [Lavaplayer 2.2.7](https://github.com/lavalink-devs/lavaplayer/tree/2.2.7/main/src/main/java/com/sedmelluq/discord/lavaplayer/natives/opus) na [licencji Apache 2.0](docker/soundcloud/LICENSE).

Projekt społecznościowy. Nazwy Discord, YouTube, SoundCloud i Spotify należą do ich właścicieli.
