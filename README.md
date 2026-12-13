# Vocard · muzyka na Discordzie

Polski panel WWW, wspólna kolejka i bot dla jednego serwera Discord. Użytkownicy logują się własnym kontem Discord, wyszukują muzykę i dodają ją do kolejki na kanale głosowym. Dźwięk słychać na Discordzie.

**[YAML dla TrueNAS](deploy/docker/compose.truenas.latest.yaml)** · [Newt w trybie host](deploy/docker/compose.truenas.host.yaml) · [Co zmieniono](CHANGELOG.md) · [Budowanie i testy](docs/development.md) · [Licencje](NOTICE.md)

| Źródło | Jak korzystać |
|---|---|
| YouTube i YouTube Music | Wpisz tytuł, wykonawcę lub link. W podstawowej konfiguracji nie potrzebujesz klucza YouTube Data API. |
| Spotify | Po dodaniu kluczy wyszukuj razem z YouTube lub osobno. Bot pobiera metadane i szuka nagrania na YouTube. |
| Radio internetowe | Wklej dokładny adres strumienia dopuszczony przez administratora. Domyślne stacje to Radio Nowy Świat i FIP. |

## Instalacja na TrueNAS

Potrzebujesz TrueNAS z Dockerem i Apps, procesora x86-64 z AVX, domeny HTTPS i reverse proxy z obsługą WebSocket. Aplikacja używa **jednego kontenera** `ghcr.io/olywas/vocard:latest`. Na NAS wystarczy krótki YAML oraz prywatny katalog danych.

### 1. Przygotuj Discorda

1. W [Discord Developer Portal](https://discord.com/developers/applications) utwórz aplikację. Zapisz **Application ID**, **Client Secret** z OAuth2 i **Token** z zakładki Bot.
2. W **Bot → Privileged Gateway Intents** włącz **Server Members Intent** i **Message Content Intent**. Bot obsługuje także komendy z prefiksem `?`.
3. W **OAuth2 → Redirects** dodaj adres panelu z końcówką `/callback`, np. `https://muzyka.example.org/callback`.
4. W **Installation → Guild Install** wybierz `bot` oraz `applications.commands`. Nadaj View Channels, Send Messages, Embed Links, Read Message History, Connect i Speak na potrzebnych kanałach. Zainstaluj bota na serwerze.
5. W ustawieniach Discorda włącz tryb deweloperski. Kliknij ikonę serwera prawym przyciskiem i skopiuj jego ID.

### 2. Wybierz YAML i wklej go w Apps

Utwórz pusty, prywatny katalog na dane. Przyznaj UID i GID `568` prawo odczytu i zapisu. Najprościej użyć datasetu z uprawnieniami POSIX. W pliku YAML zmień lewą stronę `/mnt/POOL/vocard:/config` na właściwą ścieżkę. Zachowaj `:/config`.

| Jak działa Twój Newt | Plik do wklejenia | Cel HTTP w Pangolinie |
|---|---|---|
| Własna sieć bridge na tym samym Dockerze | [compose.truenas.latest.yaml](deploy/docker/compose.truenas.latest.yaml) · wpisz nazwę istniejącej sieci w `name` | `http://vocard-web:8080` |
| Tryb host na tym samym NAS | [compose.truenas.host.yaml](deploy/docker/compose.truenas.host.yaml) | `http://127.0.0.1:47825` |

W **Apps → Discover → ⋮ → [Install via YAML](https://apps.truenas.com/managing-apps/installing-custom-apps/)** wybierz nazwę `vocard`. Wklej jeden wybrany plik. Uzupełnij pięć pól w prywatnej konfiguracji aplikacji. Zachowaj cudzysłowy wokół identyfikatorów.

| Pole | Wartość |
|---|---|
| `VOCARD_DOMAIN` | Sama domena, np. `muzyka.example.org` |
| `VOCARD_GUILD_ID` | ID serwera Discord |
| `VOCARD_CLIENT_ID` | Application ID |
| `VOCARD_CLIENT_SECRET` | Client Secret z OAuth2 |
| `VOCARD_TOKEN` | Token bota |

**Prywatne dane możesz przechowywać poza YAML-em.** Pozostaw odpowiednie pola puste i utwórz w katalogu danych plik `vocard.env`. Każde ustawienie wpisz w osobnej linii w formacie `NAZWA=wartość`. Niepuste wartości z Apps mają pierwszeństwo. Ogranicz odczyt pliku do usługi i administratora. Nie przesyłaj wypełnionego YAML-a do GitHub, zgłoszeń ani czatu.

Uruchom aplikację. Przy pierwszym starcie powstaną baza i hasła wewnętrzne. Kontener pobiera sprawdzany sumą SHA-256 moduł YouTube z GHCR. Lavalink pobiera swoje wtyczki. Zapewnij dostęp do internetu i pozostaw kilka minut na uruchomienie.

### 3. Podłącz domenę i dodaj pierwszy utwór

W [Pangolinie](https://docs.pangolin.net/manage/resources/public/targets) dodaj zasób HTTPS pod domeną z `VOCARD_DOMAIN`. Ustaw cel HTTP z tabeli. Zachowaj Host, Origin, parametry adresu i połączenia WebSocket na `/ws_user`. Panel działa od `/`. Na czas pierwszego testu ogranicz dostęp do testerów.

Otwórz domenę, zaloguj się przez Discord i wejdź na kanał głosowy. Wpisz tytuł, wybierz wynik i dodaj go do kolejki. Druga osoba na tym samym kanale zobaczy tę samą kolejkę. Możesz też użyć `/play` na Discordzie. Część operacji wymaga roli DJ lub uprawnień administratora serwera.

Panel otwiera się po polsku. Zmienisz to w **Ustawienia → Język** w menu profilu. Język wiadomości bota administrator ustawia oddzielnie przez `/settings language`, wybierając `PL`.

## Opcjonalne integracje

- **Spotify** — w [panelu dewelopera](https://developer.spotify.com/dashboard) utwórz aplikację Web API. Wpisz `SPOTIFY_CLIENT_ID` i `SPOTIFY_CLIENT_SECRET` do `vocard.env`. Bez tej pary możesz korzystać z YouTube i radia. Wyniki i dostępność nagrań zależą od usług zewnętrznych.
- **Radio** — ustaw `VOCARD_RADIO_URLS` na listę pełnych, zaufanych adresów strumieni oddzielonych przecinkiem. Własna lista zastępuje domyślną. Do pierwszej próby możesz wkleić `https://icecast.radiofrance.fr/fip-midfi.mp3`.

Po edycji `vocard.env` uruchom aplikację ponownie. Nie udostępniaj jej katalogu przez WWW. Ogranicz ruch kontenera do sieci administracyjnej i usług LAN. Wszystkie procesy pracują w jednym kontenerze pod tym samym użytkownikiem. Współdzielą zasoby i uprawnienia do katalogu danych.

## Aktualizacja i kopia danych

1. Zatrzymaj aplikację. Wykonaj migawkę całego katalogu `/config` razem z ukrytym `.runtime-secrets.json`. Zachowaj również prywatne ustawienia z Apps.
2. Pobierz nowszy obraz i ponownie wdróż aplikację z tym samym katalogiem. `pull_policy: always` wymusza sprawdzenie obrazu przy wdrożeniu. Samo opublikowanie kolejnej wersji nie podmienia działającego kontenera.
3. Sprawdź logowanie i odsłuch na Discordzie. W razie potrzeby przywróć razem poprzedni obraz z tagiem SHA i odpowiadającą mu migawkę. Używaj jednej instancji na katalog.

Przy błędzie `502` sprawdź sieć Newta i cel z tabeli. Przy zapętleniu logowania sprawdź zgodność domeny, HTTPS i adresu OAuth2. `/health` potwierdza dostęp do panelu. Gotowość połączenia z botem i bazą sprawdza dodatkowo Docker. Błędy startu zawierają kod i identyfikator `reference` w logach aplikacji.
