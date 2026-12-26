# Vocard · muzyka na Discordzie

[English overview](README.md) · [Installation in English](docs/setup.md)

Polski panel WWW, wspólna kolejka i bot dla jednego serwera Discord. Użytkownicy logują się własnym kontem Discord, wyszukują muzykę i dodają ją do kolejki na kanale głosowym. Dźwięk słychać na Discordzie.

**[TrueNAS · dwa kontenery](deploy/docker/compose.truenas.split.yaml)** · [Jeden kontener](deploy/docker/compose.truenas.latest.yaml) · [Wzór vocard.env](deploy/docker/vocard.env.example) · [Co zmieniono](CHANGELOG.md) · [Budowanie i testy](docs/development.md) · [Licencje](NOTICE.md)

| Źródło | Jak korzystać |
|---|---|
| YouTube i YouTube Music | Wpisz tytuł, wykonawcę lub link. W podstawowej konfiguracji nie potrzebujesz klucza YouTube Data API. |
| Spotify | Po dodaniu kluczy panel automatycznie przeszukuje też Spotify. Możesz wkleić link. Bot pobiera metadane i szuka nagrania na YouTube. |
| SoundCloud | Wpisz tytuł lub wklej publiczny link do utworu lub playlisty. Bot pobiera dźwięk z SoundCloud. Nie musisz dodawać klucza. |
| Radio internetowe | Wybierz jedną z 38 stacji i kanałów. Filtry obejmują Polskę, USA i pozostałe kraje. Możesz też dodawać własne stacje. |

## Co teraz gra

W dolnym pasku kliknij podlinkowany tytuł, żeby otworzyć bieżący utwór w nowej karcie. Pasek pokazuje jeden link do YouTube, YouTube Music, Spotify, SoundCloud, Bandcamp, Vimeo lub Niconico. Jeśli źródło dostarczy bezpośredni adres HTTPS pliku MP3, pasek może też otworzyć ten plik. Wyszukiwarka nadal przyjmuje wyłącznie dozwolone źródła. Przy radiu i utworach bez takiego adresu link znika.

W sekcji **Kolejka → Teraz gra** kliknij podlinkowany tytuł, żeby otworzyć utwór u źródła. Gdy stacja radiowa podaje tytuł i wykonawcę, kliknięcie tytułu wyszukuje piosenkę w YouTube.

W sekcji **Dalej w kolejce** otwórz menu **⋯**, żeby skopiować dane piosenki lub skorzystać z linku do źródła, jeśli jest dostępny. Osoby z uprawnieniami DJ-a mogą kliknąć kosz obok menu, by usunąć jedną pozycję. Jeśli w międzyczasie pod tym numerem jest już inny utwór, panel odświeży kolejkę. Sprawdź ją przed ponownym kliknięciem.

Jeśli stacja podaje dane utworu, na dolnym pasku i w sekcji **Teraz gra** zobaczysz tytuł i wykonawcę. Kliknij tytuł, żeby wyszukać piosenkę na YouTube. Podczas słuchania radia sekcja **Ostatnio w radiu** pod bieżącym utworem pokazuje wcześniejsze piosenki ze wspólnej historii sesji. Historia mieści do 12 wpisów. Podczas audycji lub przy braku danych nadawcy zobaczysz nazwę stacji. Dotyczy to też TOK FM i Radia Plus Warszawa.

## TrueNAS z osobnym panelem i audio

**[Krótki YAML dla dwóch usług](deploy/docker/compose.truenas.split.yaml) wymaga obrazu 1.4.1 lub nowszego.** Przy aktualizacji z 1.4.1 zachowaj dotychczasowe ustawienia i dane. Pobierz obraz 1.4.2 lub nowszy i odtwórz oba kontenery. Przy pierwszej instalacji przygotuj prywatny katalog danych i w nim pusty podfolder `web`. Każda usługa ma jedno mapowanie. Nie musisz tworzyć dodatkowych wolumenów. Poprzednie pliki dla jednej i dwóch usług nadal działają po aktualizacji samego obrazu.

| Sekcja | Podaj w konfiguracji | Co obsługuje |
|---|---|---|
| `environment` w obu usługach | `VOCARD_CLIENT_ID`, `VOCARD_DOMAIN` bez `https://`, `VOCARD_GUILD_ID` | Wpisz te same trzy wartości w `vocard-web` i `vocard-audio`. Oba ID zapisz w pojedynczych cudzysłowach. |
| `vocard-web` | `VOCARD_CLIENT_SECRET` | Panel, OAuth, nginx i publiczny port panelu |
| `vocard-audio` | `VOCARD_TOKEN` i opcjonalnie oba klucze Spotify | Baza, bot, Lavalink, cipher, wysyłka do Discorda i raporty |

### Przejście na krótki YAML z jednej lub dwóch usług

1. Zachowaj **prywatną kopię** działającego YAML i ustawień. Przed aktualizacją zapisz pełne odwołanie do aktualnie uruchomionego obrazu z jego digestem (`ghcr.io/olywas/vocard@sha256:…`) lub tagiem pełnego SHA commitu. Samo `latest` nie identyfikuje wersji. Pobierz potrzebny raport audio. Zatrzymaj aplikację, po czym wykonaj migawkę całego katalogu danych razem z ukrytym `.runtime-secrets.json`. Migracja przerywa bieżące odtwarzanie.
2. **Przed pierwszym startem** utwórz w katalogu danych pusty podfolder `web` z właścicielem `568:568` i trybem `0700`. Pominięcie tego kroku może spowodować [automatyczne utworzenie katalogu przez Dockera](https://docs.docker.com/reference/compose-file/container-spec/#short-syntax) z niewłaściwymi prawami. Panel odczyta całą zawartość podfolderu. Przeznacz go wyłącznie na plik `web.json` oraz raporty w `audio/` i `jvm/`. Aplikacja sama je zapisze. Przy kolejnych uruchomieniach zachowaj je. Dotychczasowe raporty z osobnych wolumenów pozostaną poza nowym katalogiem.
3. Edytuj tę samą aplikację w TrueNAS Apps. Wstaw [nowy szablon](deploy/docker/compose.truenas.split.yaml). Zastąp `/mnt/POOL/vocard` dotychczasową ścieżką **w obu wierszach**. Audio ma cały katalog z prawem zapisu, web tylko końcówkę `/web:/config:ro`. Nie podstawiaj całego katalogu danych pod panel. Pozostaw UID i GID 568 oraz nazwy usług. Uruchamiaj jedną instancję bazy na tym katalogu.
4. Zachowaj dotychczasowe IP, port, domenę i adres OAuth z końcówką `/callback`. Wystaw tylko port WWW przekierowany na 8080. Port 8002 służy wyłącznie do komunikacji bota z panelem w sieci Compose. Wypełnij pola z tabeli. Pozostaw `VOCARD_CLIENT_SECRET` wyłącznie w web. Prywatny `vocard.env` z tokenem, Spotify lub `VOCARD_RADIO_URLS` może zostać w głównym katalogu audio. Nie umieszczaj go w podfolderze `web`. Przepisz własne ustawienia radia, jeśli były w starym YAML. Nie udostępniaj wypełnionego YAML.
5. Uruchom aplikację. W **Workloads** sprawdź obie usługi, zaloguj się i sprawdź kolejkę, playlisty, raport i odsłuch. Po restarcie samego web może być potrzebne ponowne logowanie Discord. Bot ponawia połączenie z panelem co 10 s. Restart całej aplikacji zatrzymuje również audio.

**Powrót do poprzedniego układu.** Zatrzymaj obie usługi. Przywróć poprzedni YAML i prywatne ustawienia, zachowując ten sam katalog danych. Aby wrócić do konkretnej wersji, w polu `image:` poprzedniego YAML wstaw zapisane w kroku 1 pełne odwołanie z digestem lub tagiem commitu. Uruchom aplikację i sprawdź wersję w ustawieniach konta. Jeśli potrzebujesz odzyskać dane, zachowaj aktualną kopię i przywróć razem bazę i odpowiadający jej plik kluczy z jednej migawki. Nie usuwaj wolumenów podczas zmiany układu.

**Diagnostyka.** `RUNTIME_LINK_TIMEOUT` oznacza, że w ciągu 120 s panel nie odczytał kluczy. Sprawdź najpierw logi audio, obie ścieżki oraz właściciela podfolderu `web`. Przy `RUNTIME_LINK_PERMISSIONS` sprawdź UID 568, tryb `0700` katalogu i `0600` pliku. Od 1.4.2 w trybie compact plik może mieć też `0700`. Kod `RUNTIME_LINK_TEMP_PERMISSIONS` wskazuje na prawa dziedziczone przez nowy plik przed zapisem kluczy. [Diagnostyka uprawnień](docs/runtime-permissions.md). Zapisz identyfikator `reference` z logu usługi. Przy `IPC_SEND_QUEUE_FULL` lub `IPC_SEND_TIMEOUT` panel nadrabia stan po ponownym połączeniu. Sprawdź kolejkę przed ponowieniem ostatniego polecenia. Wykresy CPU, sieci i pamięci w panelu dotyczą kontenera audio. Obciążenie web sprawdzisz osobno w statystykach kontenerów.

## Instalacja na TrueNAS z jednym kontenerem

Potrzebujesz TrueNAS z Dockerem i Apps, procesora x86-64 z AVX, domeny HTTPS i reverse proxy z obsługą WebSocket. Aplikacja używa **jednego kontenera** `ghcr.io/olywas/vocard:latest` uruchamianego jako UID i GID `568`. Na NAS wystarczy krótki YAML oraz prywatny katalog danych. Klucze możesz przechowywać w osobnym pliku.

### 1. Przygotuj Discorda

1. W [Discord Developer Portal](https://discord.com/developers/applications) utwórz aplikację. Zapisz **Application ID**, **Client Secret** z OAuth2 i **Token** z zakładki Bot.
2. W **Bot → Privileged Gateway Intents** włącz **Server Members Intent** i **Message Content Intent**. Bot obsługuje także komendy z prefiksem `?`.
3. W **OAuth2 → Redirects** dodaj adres panelu z końcówką `/callback`, np. `https://muzyka.example.org/callback`.
4. W **Installation → Guild Install** wybierz `bot` oraz `applications.commands`. Nadaj View Channels, Send Messages, Embed Links, Read Message History, Connect i Speak na potrzebnych kanałach. Zainstaluj bota na serwerze.
5. W ustawieniach Discorda włącz tryb deweloperski. Kliknij ikonę serwera prawym przyciskiem i skopiuj jego ID.

Jeśli w **Ustawienia serwera → Integracje** widać komunikat „Aplikacja nie ma bota na tym serwerze”, zainstaluj aplikację ponownie z zakresem `bot`. Same komendy mogą działać bez członka bota. W panelu osoba zarządzająca serwerem może użyć przycisku **Dodaj bota do tego serwera** przy błędzie dostępu do serwera. Zachowaj istniejącą integrację. Webhook nie jest potrzebny.

### 2. Wklej [YAML dla TrueNAS](deploy/docker/compose.truenas.latest.yaml) w Apps

W **Apps → Discover → ⋮ → [Install via YAML](https://apps.truenas.com/managing-apps/installing-custom-apps/)** wybierz nazwę `vocard`. Wklej plik i zmień dwie wartości.

- `/mnt/POOL/vocard` — prywatny katalog danych na NAS z prawem odczytu i zapisu dla UID i GID `568`. Przy pierwszej instalacji użyj pustego katalogu. Zachowaj końcówkę `:/config`.
- `192.168.1.50` — stały adres LAN Twojego NAS-a widoczny dla reverse proxy. Port `47825` musi być wolny.

Podaj pięć wymaganych wartości w jednym z dwóch miejsc.

- **Prywatny plik na NAS** — skopiuj [pusty wzór z opisem pól](deploy/docker/vocard.env.example), zmień nazwę na `vocard.env` i uzupełnij go w katalogu danych. Przy ścieżce z przykładu będzie to `/mnt/POOL/vocard/vocard.env`. W kontenerze ten sam plik jest widoczny jako `/config/vocard.env`. Wartości w YAML-u pozostaw puste. Przy zmianie tego pliku wystarczy ponowne uruchomienie aplikacji.
- **Bezpośrednio w Apps** — wpisz wartości w pojedynczych cudzysłowach przy odpowiednich polach YAML-a. Niepuste wartości z Apps mają pierwszeństwo przed plikiem. Po zmianie zapisz konfigurację i ponownie wdróż aplikację.

| Pole | Do czego służy | Skąd wziąć wartość |
|---|---|---|
| `VOCARD_DOMAIN` | Adres panelu i powrót z logowania | Domena panelu, np. `muzyka.example.org`, bez `https://` i ścieżki |
| `VOCARD_GUILD_ID` | Wskazuje serwer, którego członkowie mogą się zalogować | [Discord → Ustawienia użytkownika → Zaawansowane → Tryb dewelopera](https://support.discord.com/hc/pl/articles/206346498-Gdzie-znajd%C4%99-ID-u%C5%BCytkownika-serwera-wiadomo%C5%9Bci). Kliknij prawym przyciskiem ikonę serwera i wybierz **Kopiuj ID serwera** |
| `VOCARD_CLIENT_ID` | Identyfikuje aplikację bota i panelu | [Discord Developer Portal](https://discord.com/developers/applications) → aplikacja → General Information → Application ID |
| `VOCARD_CLIENT_SECRET` | Logowanie do panelu przez Discord | Ta sama aplikacja → OAuth2 → Client Secret |
| `VOCARD_TOKEN` | Łączy bota z Discordem | Ta sama aplikacja → Bot → Token. [Reset Token](https://docs.discord.com/developers/quick-start/getting-started) tworzy nowy token i unieważnia poprzedni |

**Chroń klucze.** Ogranicz odczyt pliku do usługi i administratora. Nie publikuj wypełnionego YAML-a ani `vocard.env`. Przy logowaniu do panelu nikt nie musi znać tych kluczy.

Uruchom aplikację. Przy pierwszym starcie powstaną baza i hasła wewnętrzne. Kontener pobiera sprawdzany sumą SHA-256 moduł YouTube z GHCR. Lavalink pobiera swoje wtyczki. Zapewnij dostęp do internetu i pozostaw kilka minut na uruchomienie.

### 3. Podłącz domenę i dodaj pierwszy utwór

W swoim reverse proxy skieruj **`https://muzyka.example.org` → `http://192.168.1.50:47825`**. Użyj domeny z `VOCARD_DOMAIN` i adresu LAN z YAML-a. Przekazuj całą ścieżkę od `/` z parametrami, oryginalne nagłówki `Host` i `Origin` oraz WebSocket na `/ws_user`. W Discordzie adres powrotu musi być taki sam jak publiczny adres panelu z dopisanym `/callback`.

Port `47825` udostępnia HTTP w sieci lokalnej. Ogranicz dostęp do niego do swojej bramki i nie przekierowuj go z internetu. Użytkownikom podaj wyłącznie adres HTTPS.

Otwórz domenę i zaloguj się przez Discord. Muzykę możesz wyszukiwać od razu. Aby ją odtworzyć, wejdź na kanał głosowy na Discordzie i kliknij utwór w wynikach panelu. Jeśli bot jeszcze nie gra, dołączy do Ciebie. Druga osoba na tym samym kanale zobaczy tę samą kolejkę. Na Discordzie możesz też użyć `/connect` lub `/play` z tytułem. Część operacji wymaga roli DJ lub uprawnień administratora serwera.

Na prywatnym kanale głosowym nadaj botowi uprawnienia **Wyświetlanie kanału**, **Łączenie** i **Mówienie**. Sprawdź ustawienia tego konkretnego kanału, nawet jeśli bot odpowiada na komendy tekstowe. Nie trzeba upubliczniać kanału ani przyznawać botowi roli administratora.

Sesja panelu trwa maksymalnie godzinę. Panel ponownie sprawdza członkostwo co pięć minut. Gdy Discord pozwala skorzystać z udzielonej wcześniej zgody, [ponowne logowanie pomija ekran autoryzacji](https://docs.discord.com/developers/topics/oauth2#authorization-code-grant). Po ręcznym wylogowaniu panel wymaga ponownego potwierdzenia.

## Muzyka w panelu

Wspólne pole przeszukuje równolegle YouTube, SoundCloud i skonfigurowane Spotify. Wyniki pojawiają się w miarę odpowiedzi serwisów. Sprawdź oznaczenie źródła i wybierz nagranie. Link do konkretnego nagrania trafia tylko do właściwego serwisu. Dostępność nagrań może zależeć od kraju i ograniczeń wydawcy.

Gdy źródło zgłosi błąd, bot pozwala wybrzmieć dźwiękowi z bufora. Po zakończeniu takiego utworu wyłącza powtarzanie i przechodzi do następnego. Przy kolejnych błędach w krótkim odstępie ogranicza częstotliwość prób.

- **Odkrywaj** pokazuje pierwsze 50 dostępnych utworów z [listy YouTube Music dla Polski](https://www.youtube.com/playlist?list=PL4fGSI1pDJn68fmsRw9f6g-NzU5UA45v1). [Ranking](https://support.google.com/youtubemusic/answer/9014376?hl=pl) uwzględnia też zagraniczne nagrania popularne w Polsce. Bot przechowuje wyniki przez godzinę.
- **Główna** pokazuje utwory z ostatnich 25 odtworzeń zleconych przez Ciebie i rekomendacje. Gdy pobieranie się nie uda, możesz ponowić próbę bez odświeżania strony.
- **Wyszukiwarka** uruchamia się po wpisaniu co najmniej trzech znaków i 0,8 sekundy przerwy. Naciśnij Enter lub kliknij lupę, żeby od razu wyszukać także krótszą nazwę.

### Przeciąganie ze Spotify

Przeciągnij pełny link do utworu Spotify do okna panelu. Zobaczysz go w polu **Szukaj**. Wybierz wynik, żeby dodać utwór. Możesz też upuścić link bezpośrednio na otwartą **Kolejkę** po prawej. Gdy panel rozpozna jeden utwór, doda go na końcu. Link do playlisty w obu miejscach otwiera podgląd z wyborem.

Po potwierdzeniu dodania panel usuwa użyte zapytanie. Zachowuje nowszy tekst i nie czyści pola po błędzie. Jeśli aplikacja nie przekazuje pełnego adresu, wklej go ręcznie w **Szukaj**.

### Playlisty Spotify

Wklej w **Szukaj** pełny adres `https://open.spotify.com/playlist/…` lub URI `spotify:playlist:…`. Samo wklejenie otwiera podgląd. Wybierz jedną z trzech akcji.

1. **Dodaj całość do kolejki** dodaje dostępne utwory na Twoim kanale głosowym.
2. **Dodaj zaznaczone do kolejki** dodaje tylko wybrane pozycje w kolejności z listy. Zaznaczanie działa też po otwarciu playlisty z lewego menu.
3. **Dodaj do playlist** zapisuje playlistę online na Twoim koncie w panelu. Możesz też wybrać **Utwórz playlistę → Online** i podać własną nazwę.

Pod nazwą zaimportowanej playlisty w lewym menu widać nick osoby, która zapisała ją z Discorda. Po otwarciu playlisty zobaczysz też właściciela w Spotify. Kliknij jego nazwę, żeby przejść do profilu, jeśli Spotify udostępnia identyfikator. Przy starszych zapisach może brakować nicku. Synchronizacja uzupełni dostępne dane właściciela.

Zaznaczony wiersz zmienia kolor. Przycisk **Dodaj zaznaczone do kolejki** pokazuje liczbę wybranych utworów, a po wysłaniu panel potwierdza wynik. Przy synchronizacji w otwartym widoku zaznaczenia pozostają przy swoich utworach, o ile wciąż są dostępne.

Bot sprawdza aktualizacje co około 24 godziny. W otwartej playliście wybierz **⋯ → Synchronizuj teraz**, żeby odświeżyć ją od razu. Synchronizacja kopiuje bieżącą zawartość ze Spotify wraz z kolejnością i usunięciami. Zachowuje lokalną nazwę i nie zmienia odtwarzanej kolejki. Przy błędzie albo pustym wyniku pozostaje ostatnia udana kopia.

Podgląd obejmuje do 1000 dostępnych utworów i jest ważny przez 10 minut. Zapisana lista mieści do 500 utworów. Do kolejki obowiązuje także pozostałe miejsce oraz ustawienia powtórzeń serwera. Panel podaje liczbę pominiętych pozycji, m.in. plików lokalnych i podcastów.

Potrzebne są oba klucze Spotify opisane poniżej. Najlepiej użyć publicznej playlisty utworzonej przez użytkownika. Spotify może odmówić odczytu list prywatnych i redakcyjnych. [Zasady dostępności pozycji w API](https://developer.spotify.com/personal/documentation/web-api/reference/get-playlists-items). Bot korzysta z metadanych utworów, a dźwięk wyszukuje na YouTube.

## Konsola DJ

Dołącz do kanału głosowego z botem i otwórz **Konsola DJ**. Sterowanie wymaga uprawnień DJ-a. Zmiany dźwięku słyszy cały kanał.

- Przeciągnij tempo lub tonację w poziomie. Pod każdą wartością ustaw osobny czas płynnej zmiany od 0 do 5 s. Domyślnie trwa ona sekundę. Ustaw 0 s, jeśli chcesz zmienić wartość od razu. Przytrzymaj brzeg płyty i obracaj ją, żeby wykonać scratch. Etykieta na środku służy do przewijania. Punkty A, B i C przechowują pozycje w bieżącym utworze.
- W **Korektorze** wybierz profil i reguluj 15 pasm albo trzy pokrętła. Wykres pokazuje wpływ filtra w dB. Ręczne podbicie może powodować przester.
- W **Efektach** wszystkie dziewięć efektów jest dostępnych bez przewijania listy. **OFF** w lewym górnym rogu wyłącza efekty z zachowaniem korektora, tempa i tonacji. **Wejście** i **Wyjście** regulujesz niezależnie od 0 do 5 s. Ustaw 0 s, aby zmienić efekt od razu.
- Włącz **Przejście automatyczne**, żeby połączyć końcówkę utworu z początkiem następnego, lub wybierz **Przejdź teraz**, żeby zacząć miks od razu. Ustaw od 1 do 12 s nakładania. Suwak zmienia szerokość nakładania na wykresie. Podgląd pokazuje „Utwór 1 · Aktualny” i „Utwór 2 · Następny” nawet przy pustej kolejce. Przy wyłączonej automatyce widać dwie osobne linie. Po rozpoczęciu miksu wskaźnik podąża za pozycją silnika, także przy przejściu ręcznym. Drugi utwór gra dalej od miejsca, do którego doszedł podczas miksu.
- Do miksu potrzebne są dwa utwory z możliwością przewijania. Dodaj do kolejki pełny utwór dłuższy niż czas nakładania przy wybranym tempie. Wyłącz powtarzanie pojedynczego utworu. Radio na żywo nie obsługuje scratchu ani przejść.
- **Edytuj układ** pozwala przestawiać bloki i zmieniać ich rozmiar. Przeglądarka zapamiętuje układ dla Twojego konta.

## Co można ustawić w przeglądarce?

- **Profil → Ustawienia** — język panelu, tryb ciemny i kolor interfejsu. Panel domyślnie otwiera się po polsku.
- **Awatar → Ustawienia → Diagnostyka audio** — dla osób zarządzających serwerem. Wybierz ostatnią minutę, 5, 15 lub 60 minut. Otwórz **Więcej pomiarów**, rozwiń zdarzenie albo użyj **Pobierz raport**. Bot zbiera próbki co około sekundę także przy zamkniętym panelu. Widoczny panel pobiera kolejne pomiary na żywo. Czasy na ekranie są lokalne, a plik JSONL używa UTC.
- **Serwer → wybierz kartę serwera** — język wiadomości bota, prefiks komend, tryb kolejki, rola DJ-a, tryb 24/7, głosowania i obsługa duplikatów. Kartę znajdziesz w sekcji **Moje serwery** lub, gdy już słuchasz, w **Słuchasz na kanale**. Zatwierdź przez **Zapisz zmiany**. Język bota możesz też zmienić na Discordzie przez `/settings language`, wybierając `PL`.
  Po minucie bez ludzi bot opuszcza kanał, nawet gdy gra muzyka lub radio. Powrót słuchacza w ciągu minuty anuluje odliczanie. Inne boty nie liczą się jako słuchacze. Tryb 24/7 pozwala zostać na kanale podczas ciszy, dopóki jest tam ktoś z ludzi.
- **Dostęp do ustawień serwera** wynika z uprawnień konta na Discordzie. Ma go właściciel, administrator oraz osoba z uprawnieniem **Zarządzanie serwerem**. Nie zakładasz osobnego konta administratora Vocarda. Sama rola DJ-a nie daje tych uprawnień.

Dane Discorda, klucze Spotify i opcjonalną listę dozwolonych adresów konfiguruje administrator instalacji. Te wartości aplikacja odczytuje przy starcie z Apps lub `vocard.env`.

## Opcjonalne integracje

- **Spotify** — w [panelu dewelopera Spotify](https://developer.spotify.com/dashboard) wybierz aplikację Web API. W [Settings](https://developer.spotify.com/personal/documentation/web-api/tutorials/getting-started) skopiuj **Client ID** do `SPOTIFY_CLIENT_ID` oraz **View client secret** do `SPOTIFY_CLIENT_SECRET`. Wpisz obie wartości w `vocard.env` lub uzupełnij oba pola w prywatnym YAML-u. Możesz zostawić oba puste i uzupełnić je później.
- **YouTube i YouTube Music** — w tej konfiguracji nie trzeba tworzyć klucza Google ani wpisywać danych konta. Wyszukiwanie i odtwarzanie zależą od dostępności usług i konkretnego nagrania.
- **Radio → Importuj stacje** lub **Serwer → wybrany serwer → Zarządzaj stacjami radiowymi** otwiera edytor dla właściciela i administratora serwera Discord. Dodaj publiczny strumień MP3 przez HTTPS, wczytaj JSON lub M3U albo wklej listę M3U. Kliknij **Zapisz stacje**. Pojawią się w zakładce **Własne** bez restartu. [Przykłady importu i ograniczenia (EN)](docs/radio.md).
- **Radio** działa od razu. Dołącz do kanału głosowego, otwórz **Radio** i wybierz stację. Jeśli coś już gra, stacja trafia na koniec kolejki. DJ lub administrator może użyć **Odtwórz teraz**. Radio nadaje bez końca, więc użyj **Pomiń**, aby przejść do następnego utworu.
- [Katalog stacji](src/bot/voicelink/stations.json) zawiera między innymi RMF FM, Radio ZET, ESKĘ, VOX FM, TOK FM, Radio 357 i Radio Nowy Świat. Panel pobiera loga z [MyRadioOnline](https://myradioonline.pl/) i [Radio France](https://charte.radiofrance.fr/fip.php). Jeśli logo się nie załaduje, zobaczysz domyślną okładkę. Stacje mogą zmieniać adresy lub ograniczać dostęp regionalnie.
- Opcjonalne `VOCARD_RADIO_URLS` **zastępuje** listę domyślną. Podaj zaufane pełne adresy oddzielone przecinkiem. Przy ustawionej liście zapis z panelu jest zablokowany. Zostaw to pole puste, aby używać standardowego katalogu i edytora. Używaj publicznych strumieni bez prywatnych tokenów.

Po edycji `vocard.env` uruchom aplikację ponownie. Nie udostępniaj jej katalogu przez WWW. Ogranicz ruch kontenera do sieci administracyjnej i usług LAN. W wariancie pojedynczym wszystkie procesy współdzielą zasoby i uprawnienia do katalogu danych.

## Dźwięk i krótkie przerwy

Panel przez HTTPS i WebSocket wysyła polecenia. Lavalink pobiera nagranie na serwerze i wysyła dźwięk przez UDP do Discorda. Możesz zamknąć kartę w trakcie utworu. Rozszerzenie przeglądarki, takie jak uBlock Origin, nie filtruje tego strumienia. Bot nie uruchamia odtwarzacza WWW YouTube. Reklam nagranych w samym materiale nie pomija.

Suwak głośności w panelu działa dla całego kanału. Aby ściszyć muzykę tylko dla siebie, zmień głośność bota u siebie w Discordzie. W 1.3.1 silnik przechowuje zapas dźwięku przed efektami i łagodnie zmienia głośność przez 60 ms. Koduje do Opus również przy 100% głośności i wyłączonych efektach. To dodatkowa praca dla procesora przy źródłach w formacie Opus.

Od wersji 1.3.0 na Linuksie osobny proces `vocard-udp` wysyła przygotowane przez Lavalink pakiety głosowe. Startuje z 30 ms zapasu. Krótkie zatrzymanie samej Javy można dzięki temu przetrwać, jeśli w kolejce jest dość gotowych pakietów. Przy awarii nadajnika bot wraca do wbudowanej kolejki Koe. W raporcie audio szukaj `pacer_sent`, `pacer_send_errors` i `pacer_fallbacks`. To pomiary lokalne, bez potwierdzenia odbioru przez Discord.

Od wersji 1.1.4 testujemy [kolejkę wysyłki UDP](https://github.com/lavalink-devs/Lavalink/blob/4.3.0/LavalinkServer/src/main/java/lavalink/server/config/KoeConfiguration.kt) o długości 600 ms zamiast 400 ms. Pozwala ona dłużej wysyłać dźwięk podczas krótkiego zastoju producenta ramek. Po pauzie lub zatrzymaniu możesz jeszcze usłyszeć około 0,6 s dźwięku. Dane źródłowe są nadal buforowane do 8 s. Opóźnienia już wysłanych pakietów koryguje odbiornik.

Od 1.3.1 przełączenie efektu działa na kolejnych ramkach również w radiu. Zmiana nadal musi przejść przez kolejkę wysyłki i bufor słuchacza. Starszy węzeł audio może przy zmianie efektu przewinąć utwór do bieżącej pozycji. Jeśli to się nie uda, w raporcie pojawi się `AUDIO_FILTER_REFRESH_FAILED`.

Jeśli słyszysz przerwy albo zmiany tempa, [zgłoś problem na GitHubie](https://github.com/olywas/vocard/issues/new?template=audio.yml). Podaj wersję, źródło, godzinę i strefę czasową oraz wybrane pomiary z diagnostyki audio. Zgłoszenie jest publiczne. Nie dołączaj pełnego raportu ani konfiguracji.

Od wersji 1.1.7 w ostatnich 12 sekundach nagrania bot może przygotować w RAM do około 8 sekund następnego utworu. Gdy kolejka jest pusta i działa autoodtwarzanie, bot zaczyna od sprawdzenia rekomendacji w ostatnich 20 sekundach. Zmiana utworu lub ustawień może unieważnić przygotowany dźwięk. Wtedy nagranie startuje zwykłą drogą. Przy aktywnych efektach i powtarzaniu przygotowanie jest wyłączone. Podczas słuchania radia HTTP bot próbuje przygotować pierwszy utwór dodany do pustej kolejki. Przy ręcznym pominięciu stacji może wykorzystać gotowe ramki przez maksymalnie 2,5 s od zatrzymania radia i do 20 s od rozpoczęcia przygotowania. Przycisk Stop anuluje przygotowanie. Pozostałe transmisje na żywo nie korzystają z tej funkcji. Bot nie zapisuje plików z piosenkami na dysku.

Komenda `/ping` pokazuje opóźnienie bramy obsługującej polecenia i ostatni dostępny wynik dla bramy głosowej. Oba dotyczą połączeń sterujących. Pomiar głosu pochodzi z ostatniej aktualizacji odtwarzacza, która może powtarzać ten sam wynik. Żaden z tych pingów nie mierzy czasu dostarczenia dźwięku UDP do słuchacza. Przy automatycznym wyborze regionu Discord sam dobiera serwer głosowy. Ustawienie regionu dotyczy całego kanału.

Jeśli przerywa, puść jeden utwór przez ponad dwie minuty bez pauzy i przewijania. Zanotuj godzinę z sekundami i porównaj ją u dwóch słuchaczy, najlepiej w różnych sieciach. Powtórz próbę z radiem. Po zakłóceniu odczekaj minutę, potem wybierz **Awatar → Ustawienia → Diagnostyka audio → Pobierz raport**. Wykresy pokazują ping połączenia głosowego i odstępy w lokalnej wysyłce UDP. Brak przerwy w wysyłce nie przesądza o tym, co było słychać. Raport można też odczytać w powłoce działającego kontenera.

```sh
python /opt/bot/audio_report.py | tail -n 40
```

Raport ma format JSON Lines i używa czasu UTC. Zawiera wybrane parametry techniczne bez nagrań, tytułów, adresów strumieni, tokenów i identyfikatorów użytkowników. Dane są rotowane w katalogu tymczasowym kontenera. Na zdarzenia przeznaczono 2 MiB, na dzienniki Javy około 1 MiB, a na bieżącą godzinę pomiarów 1 047 600 bajtów. Eksport z panelu zawiera też próbki `AUDIO_LIVE`. Wersja konsolowa domyślnie pokazuje tylko zdarzenia. Zapisz raport przed wymianą kontenera. Aby sprawdzić wersję, kliknij swój awatar i wybierz **Ustawienia → Wersja aplikacji**.

**Jak odczytać spadek na wykresie**

- Pomiary Lavalinka trafiają na wykres w chwili zakończenia okna pomiarowego. W raporcie JSONL odejmij `engine_age_ms` od czasu wpisu, aby uzyskać ten sam moment dla danych silnika. Czas botowych pomiarów UDP i CPU pozostaje bez zmian.
- W Linuksie raport może zawierać [statystyki planisty](https://docs.kernel.org/scheduler/sched-stats.html) dla wątków wysyłających UDP. W okresie `sender_interval_ms` liczymy łączny czas oczekiwania na CPU (`sender_wait_ms`), pracy (`sender_run_ms`) i liczbę przydziałów CPU (`sender_slices`). Wiele krótkich oczekiwań może dać duży wynik. Porównaj go z `quiet_max_ms`, długością najdłuższego zastoju licznika UDP, i z `sample_max_ms`, odstępem między odczytami. Brak danych lub zerowy licznik nie wykluczają opóźnień na hoście.
- Wykres pamięci obejmuje cały kontener. Żeby sprawdzić, co rośnie, pobierz raport i porównaj wpisy `AUDIO_MEMORY` podczas odtwarzania i po zatrzymaniu muzyki. Wpisy powstają mniej więcej co 30 s, także przy zamkniętym panelu, dopóki działa połączenie z Lavalinkiem. Brak pola oznacza niedostępny pomiar.
- `anon_bytes` obejmuje pamięć anonimową, a `file_bytes` dane plików, w tym `shmem_bytes` (m.in. tmpfs). Nie dodawaj ponownie tej części do sumy. Pola `bot_anon_bytes`, `dashboard_anon_bytes`, `lavalink_anon_bytes`, `mongo_anon_bytes` i `cipher_anon_bytes` podają przybliżony rozmiar pamięci anonimowej w RAM poszczególnych procesów. Na tej podstawie można wytypować proces do sprawdzenia. Rozmiar sterty Javy wymaga oddzielnego pomiaru.
- Porównuj przyrost liczników `high_count`, `max_count`, `oom_count` i `oom_kill_count` w obrębie jednego uruchomienia kontenera. Pokazują kolejno przekroczenie progu wysokiego zużycia, próby przekroczenia limitu, sytuacje braku pamięci i procesy zakończone przez mechanizm OOM. [Opis liczników w dokumentacji Linuksa](https://docs.kernel.org/admin-guide/cgroup-v2.html#memory).
- Dane ze źródła często przychodzą porcjami. Jeżeli odczyt spada do zera, a bufor jest pełny i wychodzi około 50 ramek Opus na sekundę, odtwarzanie może być zupełnie płynne. Luka na wykresie oznacza brak pomiaru.
- Gdy bufor pustoszeje i rośnie liczba pustych odczytów, sprawdź w tym samym czasie transfer ze źródła i najdłuższy czas kodowania. Liczniki źródła i kodowania obejmują też przygotowanie następnego nagrania.
- Jeżeli ramki są gotowe, a wysyłka UDP staje, porównaj odstęp między odczytami licznika, pauzy Javy i użycie CPU. Licznik UDP dotyczy całego kontenera. Wykresy nie pokazują odbioru pakietów przez słuchacza. Pingi odświeżają się w rytmie raportów Discorda i Lavalinka.

- `AUDIO_UDP_WINDOW` co około 30 sekund odtwarzania i po pauzie podaje liczbę datagramów, błędy bufora wysyłki, najdłuższy zaobserwowany brak ruchu (`quiet_max_ms`) i odstęp między pomiarami (`sample_max_ms`). Duży odstęp ogranicza dokładność. `throttled_ms` dotyczy ograniczeń CPU, a `cpu_pressure_ms` i `memory_pressure_ms` czasu oczekiwania na zasoby w cgroup v2. `memory_bytes` obejmuje także pamięć podręczną.
- `AUDIO_UDP_GAP` to co najmniej 60 ms bez przyrostu licznika między wysyłkami. Wpis pojawia się po powrocie ruchu, najwyżej raz na 10 sekund. Licznik obejmuje cały ruch UDP kontenera, więc inny ruch może zamaskować przerwę. Nie mierzy dostarczenia pakietów ani strat po drodze. `AUDIO_UDP_UNAVAILABLE` oznacza brak pomiaru. Sprawdź dostęp do liczników w `/proc/net` bez rozszerzania uprawnień kontenera.
- Jeśli można wskazać jeden aktywny wątek wysyłający UDP, w `AUDIO_UDP_GAP` mogą pojawić się czas próbki od początku przerwy (`sender_gap_at_ms`), stan wątku (`sender_gap_state`), rodzaj oczekiwania (`sender_gap_wchan`), ostatni procesor logiczny (`sender_gap_cpu`) i przyrost czasu oczekiwania na CPU od próbki do wykrycia powrotu ruchu (`sender_gap_wait_ms`). To pojedyncza obserwacja po 50–99 ms ciszy. Brak pola, `unknown` lub zerowy przyrost nie wykluczają opóźnienia. Porównaj z odstępem między odczytami i zajętością kolejki. Nie włączaj dodatkowych uprawnień.
- `AUDIO_JVM_PAUSE` wskazuje pauzę Javy od 10 ms. Ten sam postój może wystąpić jako `gc` i `safepoint`. Nie sumuj tych czasów. Porównaj godzinę z luką UDP i dźwiękiem. Przy `RUNTIME_LAVALINK_PAUSE_LOG_UNAVAILABLE` lub `AUDIO_JVM_REPORT_UNAVAILABLE` sprawdź dostępność katalogu tymczasowego. Pozostałe pomiary działają niezależnie.

- W `AUDIO_UDP_WINDOW` pole `bursts` podaje liczbę pomiarów obejmujących co najmniej trzy wysłane datagramy w czasie do 20 ms, a `burst_max` największą taką grupę. Również inny ruch UDP może utworzyć grupę. `sample_delays` zlicza odstępy między odczytami wynoszące co najmniej 40 ms. Takich odstępów nie zaliczamy do grup.
- `AUDIO_CONTROL` i `AUDIO_PLAYBACK_START` wskazują zmianę ustawień lub początek odtwarzania. `AUDIO_NODE_DISCONNECTED` i `AUDIO_NODE_RECOVERED` dotyczą połączenia bota z Lavalinkiem. [Wznowienie sesji](https://lavalink.dev/api/index.html#resuming) pozwala zachować odtwarzacz przez maksymalnie 60 sekund po zerwaniu tego połączenia.
- Od 1.1.6 porównuj zdarzenia z tym samym losowym polem `playback`. Przy zatrzymaniu lub pauzie `origin=user` oznacza polecenie użytkownika, a `outcome=accepted` potwierdzenie przez odtwarzacz. W `AUDIO_TRACK_EVENT` szukaj też `reason=exception` i `cause_category`. Flaga `early_end=true` oznacza zakończenie co najmniej 10 s przed spodziewanym końcem według dostępnej pozycji. To wskazówka diagnostyczna. Sam wpis `finished` nie gwarantuje pełnego odsłuchu.
- `AUDIO_PREFETCH` z `outcome=accepted` potwierdza rozpoczęcie przygotowania kolejnego nagrania. Faktyczne użycie bufora potwierdza wpis `AUDIO_PREFETCH_ADOPTED` w logu Lavalinka.
- `AUDIO_PLAYBACK_STATS` podaje co około minutę liczbę ramek, obciążenie i ping połączenia głosowego w ms, w tym najwyższy zaobserwowany wynik. `unknown` oznacza brak pomiaru. `AUDIO_VOICE_PING` sygnalizuje ping co najmniej 250 ms. Sam ping nie mierzy strat dźwięku.
- `AUDIO_FRAME_GAP` z identyfikatorem `id` oznacza przynajmniej jedną pustą ramkę (`nulled`) lub niedobór co najmniej pięciu ramek w minucie (`deficit`). To sygnał do sprawdzenia źródła, obciążenia i pauz JVM. [Liczniki Lavalinka](https://lavalink.dev/api/websocket#frame-stats) nie potwierdzają dostarczenia pakietów do słuchaczy. Przy prawidłowych licznikach porównaj ten sam kanał z innym źródłem.

## Aktualizacja i kopia danych

Przy aktualizacji samego obrazu możesz zachować działający YAML. Jeśli przechodzisz na nowy przykład, zachowaj katalog danych i ustawienia, a w reverse proxy zmień cel na `http://ADRES_LAN_NAS:47825`.

1. Zatrzymaj aplikację. Wykonaj migawkę całego katalogu `/config` razem z ukrytym `.runtime-secrets.json`. Zachowaj również prywatne ustawienia z Apps.
2. W TrueNAS wybierz **Apps → vocard → Start** po zatrzymaniu aplikacji. Jeśli wybrano inną nazwę, użyj jej zamiast `vocard`. [TrueNAS odtworzy kontener](https://github.com/truenas/middleware/blob/TS-25.10.0/src/middlewared/middlewared/plugins/apps/app_scale.py#L53-L59). Przy `pull_policy: always` Compose sprawdzi obraz. Możesz go też wcześniej pobrać w powłoce TrueNAS poleceniem `sudo docker pull ghcr.io/olywas/vocard:latest`. Samo `docker restart` uruchamia dotychczasowy kontener z przypisanym obrazem.
3. Sprawdź logowanie i odsłuch na Discordzie. W razie potrzeby przywróć razem poprzedni obraz z tagiem SHA i odpowiadającą mu migawkę. Używaj jednej instancji na katalog.

Przy błędzie `502` sprawdź z sieci reverse proxy, czy odpowiada `http://192.168.1.50:47825/health` po podstawieniu adresu NAS-a. Przy zapętleniu logowania sprawdź zgodność domeny, HTTPS i adresu OAuth2. `/health` potwierdza dostęp do panelu. Gotowość połączenia z botem i bazą sprawdza dodatkowo Docker. Błędy startu zawierają kod i identyfikator `reference` w logach aplikacji.

## Typowe problemy z uruchomieniem

Jeśli po aktualizacji widać tylko czarny ekran z kółkiem, odśwież kartę klawiszami **Ctrl + Shift + R**. Od wersji 1.0.8 panel ładuje własne skrypty i czcionki z kontenera. Przy problemie ze startem po 15 sekundach pokaże link **Odśwież panel**, kod `DASHBOARD_START_FAILED` i identyfikator. Gdy połączenie z serwerem działa, ten sam identyfikator znajdziesz w logach aplikacji w TrueNAS. Do zgłoszenia wystarczą kod i identyfikator. Zachowaj dla siebie nagłówki, ciasteczka i tokeny.

- **`IPC_GUILD_UNAVAILABLE`** — sprawdź ID serwera, instalację bota i połączenie z Discordem. **`IPC_MEMBER_UNAVAILABLE`** oznacza, że bot nie potwierdził członkostwa zalogowanego konta.
- **`IPC_INIT_TIMEOUT`** lub **`IPC_INIT_FAILED`** — panel czeka na bota albo nie udało się rozpocząć sesji. Spróbuje ponownie. W logach aplikacji wyszukaj identyfikator z komunikatu. Nie udostępniaj nagłówków, ciasteczek ani tokenów.

- **`RUNTIME_SECRETS_PERMISSIONS`** — sprawdź, czy katalog danych na NAS-ie jest prywatny i dostępny dla UID `568`. Plik montowany jako `/config/.runtime-secrets.json` musi być zwykłym plikiem należącym do UID `568`, bez dostępu dla grupy i innych użytkowników. Zalecany tryb to `0600`. Aplikacja akceptuje także `0700`.
- **`PrivilegedIntentsRequired`** — w ustawieniach aplikacji Discord przejdź do **Bot → Privileged Gateway Intents**. Włącz **Server Members Intent** i **Message Content Intent**, zapisz zmiany i uruchom Vocard ponownie. [Dokumentacja Discorda](https://docs.discord.com/developers/events/gateway#privileged-intents).
- **Discord `50001` przy synchronizacji komend** — sprawdź, czy bot jest zainstalowany na właściwym serwerze przez **Guild Install** z zakresami `bot` i `applications.commands`. Porównaj ID tego serwera z `VOCARD_GUILD_ID` w Apps lub `vocard.env`. [Dokumentacja komend Discorda](https://docs.discord.com/developers/interactions/application-commands).
