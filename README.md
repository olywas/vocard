# Vocard · muzyka na Discordzie

Polski panel WWW, wspólna kolejka i bot dla jednego serwera Discord. Użytkownicy logują się własnym kontem Discord, wyszukują muzykę i dodają ją do kolejki na kanale głosowym. Dźwięk słychać na Discordzie.

**[YAML dla TrueNAS](deploy/docker/compose.truenas.latest.yaml)** · [Newt w trybie host](deploy/docker/compose.truenas.host.yaml) · [Wzór vocard.env](deploy/docker/vocard.env.example) · [Co zmieniono](CHANGELOG.md) · [Budowanie i testy](docs/development.md) · [Licencje](NOTICE.md)

| Źródło | Jak korzystać |
|---|---|
| YouTube i YouTube Music | Wpisz tytuł, wykonawcę lub link. W podstawowej konfiguracji nie potrzebujesz klucza YouTube Data API. |
| Spotify | Po dodaniu kluczy wyszukuj razem z YouTube lub osobno. Bot pobiera metadane i szuka nagrania na YouTube. |
| Radio internetowe | Wklej dokładny adres strumienia dopuszczony przez administratora. Domyślne stacje to Radio Nowy Świat i FIP. |

## Instalacja na TrueNAS

Potrzebujesz TrueNAS z Dockerem i Apps, procesora x86-64 z AVX, domeny HTTPS i reverse proxy z obsługą WebSocket. Aplikacja używa **jednego kontenera** `ghcr.io/olywas/vocard:latest`. Na NAS wystarczy krótki YAML oraz prywatny katalog danych. Klucze możesz przechowywać w osobnym pliku.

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

W **Apps → Discover → ⋮ → [Install via YAML](https://apps.truenas.com/managing-apps/installing-custom-apps/)** wybierz nazwę `vocard`. Wklej jeden wybrany plik. Przed pierwszym startem podaj pięć wymaganych wartości. Możesz to zrobić na dwa sposoby.

- **Prywatny plik na NAS** — pobierz [pusty wzór z opisem pól](deploy/docker/vocard.env.example), zmień nazwę na `vocard.env` i uzupełnij go w katalogu danych. Przy ścieżce z przykładu będzie to `/mnt/POOL/vocard/vocard.env`. W kontenerze ten sam plik jest widoczny jako `/config/vocard.env`. Wartości w YAML-u pozostaw puste. Przy zmianie tego pliku wystarczy ponowne uruchomienie aplikacji.
- **Bezpośrednio w Apps** — wpisz wartości w cudzysłowach przy odpowiednich polach YAML-a. Niepuste wartości z Apps mają pierwszeństwo przed plikiem. Po zmianie zapisz konfigurację i ponownie wdróż aplikację.

| Pole | Do czego służy | Skąd wziąć wartość |
|---|---|---|
| `VOCARD_DOMAIN` | Adres panelu i powrót z logowania | Domena zasobu w Pangolinie, np. `muzyka.example.org`, bez `https://` i ścieżki |
| `VOCARD_GUILD_ID` | Wskazuje serwer, którego członkowie mogą się zalogować | [Discord → Ustawienia użytkownika → Zaawansowane → Tryb dewelopera](https://support.discord.com/hc/pl/articles/206346498-Gdzie-znajd%C4%99-ID-u%C5%BCytkownika-serwera-wiadomo%C5%9Bci). Kliknij prawym przyciskiem ikonę serwera i wybierz **Kopiuj ID serwera** |
| `VOCARD_CLIENT_ID` | Identyfikuje aplikację bota i panelu | [Discord Developer Portal](https://discord.com/developers/applications) → aplikacja → General Information → Application ID |
| `VOCARD_CLIENT_SECRET` | Logowanie do panelu przez Discord | Ta sama aplikacja → OAuth2 → Client Secret |
| `VOCARD_TOKEN` | Łączy bota z Discordem | Ta sama aplikacja → Bot → Token. [Reset Token](https://docs.discord.com/developers/quick-start/getting-started) tworzy nowy token i unieważnia poprzedni |

**Chroń klucze.** Ogranicz odczyt pliku do usługi i administratora. Nie publikuj wypełnionego YAML-a ani `vocard.env`. Przy logowaniu do panelu nikt nie musi znać tych kluczy.

Uruchom aplikację. Przy pierwszym starcie powstaną baza i hasła wewnętrzne. Kontener pobiera sprawdzany sumą SHA-256 moduł YouTube z GHCR. Lavalink pobiera swoje wtyczki. Zapewnij dostęp do internetu i pozostaw kilka minut na uruchomienie.

### 3. Podłącz domenę i dodaj pierwszy utwór

W [Pangolinie](https://docs.pangolin.net/manage/resources/public/targets) dodaj zasób HTTPS pod domeną z `VOCARD_DOMAIN`. Ustaw cel HTTP z tabeli. Zachowaj Host, Origin, parametry adresu i połączenia WebSocket na `/ws_user`. Panel działa od `/`. Na czas pierwszego testu ogranicz dostęp do testerów.

Otwórz domenę, zaloguj się przez Discord i wejdź na kanał głosowy. Wpisz tytuł, wybierz wynik i dodaj go do kolejki. Druga osoba na tym samym kanale zobaczy tę samą kolejkę. Możesz też użyć `/play` na Discordzie. Część operacji wymaga roli DJ lub uprawnień administratora serwera.

## Co można ustawić w przeglądarce?

- **Profil → Ustawienia** — język panelu, tryb ciemny i kolor interfejsu. Panel domyślnie otwiera się po polsku.
- **Serwer → wybierz kartę serwera** — język wiadomości bota, prefiks komend, tryb kolejki, rola DJ-a, tryb 24/7, głosowania i obsługa duplikatów. Kartę znajdziesz w sekcji **Moje serwery** lub, gdy już słuchasz, w **Słuchasz na kanale**. Zatwierdź przez **Zapisz zmiany**. Język bota możesz też zmienić na Discordzie przez `/settings language`, wybierając `PL`.
- **Dostęp do ustawień serwera** wynika z uprawnień konta na Discordzie. Ma go właściciel, administrator oraz osoba z uprawnieniem **Zarządzanie serwerem**. Nie zakładasz osobnego konta administratora Vocarda. Sama rola DJ-a nie daje tych uprawnień.

Panel nie ma formularza do wprowadzania danych Discorda, kluczy Spotify ani listy dozwolonych stacji. Te wartości aplikacja odczytuje przy starcie z Apps lub `vocard.env`.

## Opcjonalne integracje

- **Spotify** — w [panelu dewelopera Spotify](https://developer.spotify.com/dashboard) wybierz aplikację Web API. W [Settings](https://developer.spotify.com/personal/documentation/web-api/tutorials/getting-started) skopiuj **Client ID** do `SPOTIFY_CLIENT_ID` oraz **View client secret** do `SPOTIFY_CLIENT_SECRET`. Wpisz obie wartości w `vocard.env` lub usuń znak `#` przed obiema nazwami w prywatnym YAML-u i uzupełnij pola. Klucze Spotify możesz dodać później.
- **YouTube i YouTube Music** — w tej konfiguracji nie trzeba tworzyć klucza Google ani wpisywać danych konta. Wyszukiwanie i odtwarzanie zależą od dostępności usług i konkretnego nagrania.
- **Radio** — ustaw `VOCARD_RADIO_URLS` na listę pełnych, zaufanych adresów strumieni oddzielonych przecinkiem. Własna lista zastępuje domyślną. Do pierwszej próby możesz wkleić `https://icecast.radiofrance.fr/fip-midfi.mp3`.

Po edycji `vocard.env` uruchom aplikację ponownie. Nie udostępniaj jej katalogu przez WWW. Ogranicz ruch kontenera do sieci administracyjnej i usług LAN. Wszystkie procesy pracują w jednym kontenerze pod tym samym użytkownikiem. Współdzielą zasoby i uprawnienia do katalogu danych.

## Aktualizacja i kopia danych

1. Zatrzymaj aplikację. Wykonaj migawkę całego katalogu `/config` razem z ukrytym `.runtime-secrets.json`. Zachowaj również prywatne ustawienia z Apps.
2. Pobierz nowszy obraz i ponownie wdróż aplikację z tym samym katalogiem. `pull_policy: always` wymusza sprawdzenie obrazu przy wdrożeniu. Samo opublikowanie kolejnej wersji nie podmienia działającego kontenera.
3. Sprawdź logowanie i odsłuch na Discordzie. W razie potrzeby przywróć razem poprzedni obraz z tagiem SHA i odpowiadającą mu migawkę. Używaj jednej instancji na katalog.

Przy błędzie `502` sprawdź sieć Newta i cel z tabeli. Przy zapętleniu logowania sprawdź zgodność domeny, HTTPS i adresu OAuth2. `/health` potwierdza dostęp do panelu. Gotowość połączenia z botem i bazą sprawdza dodatkowo Docker. Błędy startu zawierają kod i identyfikator `reference` w logach aplikacji.
