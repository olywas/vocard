# Budowanie i wydawanie

Kod bota znajduje się w `src/bot`, a panelu w `src/dashboard`. Zmiany wprowadzaj w źródłach JS, SCSS i katalogach tłumaczeń. Nginx i konfiguracja usług są w `docker/`. Katalog `deploy/docker/` zawiera [wariant pojedynczy](../deploy/docker/compose.truenas.latest.yaml), [wariant rozdzielony](../deploy/docker/compose.truenas.split.yaml) i [wzór prywatnych ustawień](../deploy/docker/vocard.env.example). Aplikacja działa na Linux/amd64. MongoDB wymaga procesora z AVX.

## Tytuły w radiu

`RadioDisplay` w bocie obsługuje jeden odczyt na aktywny odtwarzacz, niezależnie od liczby otwartych paneli. Co 15 s sprawdza dane nadawcy lub ograniczony fragment ICY. Po błędzie transportu odstęp rośnie do 60 s. Adresy pochodzą z zamkniętego katalogu po sprawdzeniu uprawnień stacji. Tymczasowy adres strumienia nie trafia do opisu piosenki. Pauza zawiesza odczyty, a zatrzymanie usuwa bieżący tytuł. Bot przechowuje w pamięci maksymalnie 12 różnych wpisów na czas działania odtwarzacza na kanale.

`initPlayer` i `trackUpdate` dostarczają stan początkowy. Aktualizacje `radioMetadata` obowiązują dla bieżących `guildId`, `playbackId` i stacji. Pole `radioStationId` pozwala rozpoznać stację po zatwierdzonym przekierowaniu. `AUDIO_RADIO_METADATA_FAILED` w raporcie audio pozwala znaleźć błąd po identyfikatorze z panelu. Brak piosenki w danych nadawcy jest prawidłowym stanem.

W dolnym pasku `controllerTrackLinkHtml` wybiera pojedynczy adres na podstawie źródła nagrania. Dla MP3 panel sprawdza składnię adresu HTTPS, odrzuca m.in. strumienie, adresy IP, nazwy lokalne i parametry, bez pobierania pliku lub rozpoznawania DNS. Sam link w panelu nie zmienia listy źródeł dopuszczonych w bocie. Wyszukiwanie piosenek radiowych i kopiowanie ich danych pozostają w kolejce.

## Testy lokalne

Docker pobiera pliki interfejsu przy budowie. `docker/dashboard_assets.py` sprawdza sumy SHA-512 archiwów z rejestru npm i kopiuje wskazane pliki bez uruchamiania skryptów pakietów. Przy uruchomieniu panelu poza Dockerem wykonaj `python ../../docker/dashboard_assets.py` z katalogu `src/dashboard`. Ustaw `VOCARD_RELEASE` na numer wydania, gdy udostępniasz panel poza środowiskiem testowym. Zmiana numeru odświeża odnośniki do skryptów i stylów w przeglądarce.

W czystej kopii repozytorium z Dockerem, Compose, Node.js i powłoką POSIX uruchom poniższe polecenia. Nie wkładaj do katalogu roboczego plików wdrożenia.

```sh
node tests/release.cjs
node tests/check-render.cjs
node tests/check-session.cjs
node --test tests/check-search-load.cjs
docker build --platform linux/amd64 -t vocard:latest .
sh tests/verify.sh vocard:latest
node tests/smoke-split.cjs vocard:latest
node tests/smoke-split.cjs vocard:latest --legacy
```

Test `verify.sh` uruchamia kontener i wolumen jednorazowy. Używa rzeczywistych usług i wyszukiwania. Odpowiedzi Discorda, użytkowników na kanale i start dźwięku symuluje za pomocą skryptów zamontowanych wyłącznie na czas testu. Wymaga dostępu do GHCR, repozytoriów pluginów i YouTube. Nie używa prywatnych kont.

Test `smoke-split.cjs` uruchamia osobny projekt Compose na lokalnym Dockerze. Na podstawie szablonu wystawia panel tylko w sieci testu. Sprawdza dwie sesje, odczyt raportu i strumień SSE, kolejkę z autorami oraz identyfikatory i czasy uruchomienia procesów audio podczas zatrzymania i ponownego startu web. Po restarcie loguje oba konta testowe ponownie. Zastępuje Discorda i rozruch utworu danymi testowymi. Wymaga dostępu do zależności startowych.

Od 1.4.1 `audio-compact` publikuje klucze w `/config/web/web.json`, raporty bota w `/config/web/audio/`, a pomiary i pauzy JVM w `/config/web/jvm/`. Rola `web-compact` odczytuje wyłącznie podfolder `web` zamontowany jako `/config:ro`. Nie montuj bazy ani pliku konfiguracyjnego bota w panelu. Obie role wybierają katalogi raportów również dla narzędzi uruchamianych przez `docker exec`. W obu sekcjach `environment` wpisz tę samą domenę, ID aplikacji i ID serwera. Zachowaj układ wzoru dla jednej usługi z każdym polem w osobnym wierszu.

Starszy wariant `VOCARD_ROLE=audio` publikuje dwa klucze w pliku `/run/vocard-link/web.json` przez atomową podmianę. Rola `web` sprawdza właściciela i prawa, czeka do 120 s i odświeża procesy po zmianie kluczy. Raporty i klucze montuje tylko do odczytu. Do kontroli IPC służy wyłącznie wewnętrzny adres `ws://vocard-web:8002/ws_bot`. Jeden proces wysyłający obsługuje do 32 oczekujących komunikatów w kolejności. Pełna kolejka lub blokada zapisu na 3 s wymusza ponowne połączenie i odtworzenie stanu. Połączenie ma 2 s na zamknięcie. Domyślna rola `all` zachowuje adres lokalny. [Wagi CPU Dockera](https://docs.docker.com/engine/containers/resource_constraints/) 1024 dla audio i 256 dla web działają przy konkurencji o czas procesora. Nie rezerwują rdzeni.

Po wdrożeniu sprawdź zewnętrzne HTTPS, OAuth, odmowę dla osoby spoza serwera, wspólną kolejkę i słyszalny dźwięk na dwóch kontach. Sprawdź również logowanie po odtworzeniu kontenera i kopię zapasową.

## Obciążenie panelu podczas odtwarzania

Dashboard i nginx uruchamiają się przez `nice -n 5`. Procesy głosowe zachowują dotychczasowe priorytety. W obrębie kontenera nadal obowiązuje jeden limit CPU. nginx serwuje pliki z `/opt/dashboard/static` bez uruchamiania obsługi sesji. Parametr `v` z numerem wydania umożliwia przechowywanie zasobów przez 7 dni. Po zmianie JS lub CSS przy publikacji zmień numer wydania. Bez wersji przeglądarka ponownie sprawdza aktualność pliku. Test dwóch sesji weryfikuje ETag, odpowiedź 304 i wyłączenie buforowania strony prywatnej.

Powtarzane odczyty polecanych na stronie głównej dla tej samej ścieżki i węzła korzystają z jednego zadania. Pamięć do 64 odpowiedzi po maksymalnie 32 KiB przechowuje tylko identyfikatory utworów przez 120 s. Puste wyniki i błędy są ponawiane przy kolejnym żądaniu.

Po zminimalizowaniu okna na ponad 30 sekund i przywróceniu widoku sprawdź, czy panel zachował ten sam WebSocket i wybranego bota. Przy faktycznym zerwaniu połączenia w tle panel powinien podłączyć się jeden raz po przywróceniu karty. Otwórz też drugą kartę. Pierwsza po kodzie 4001 czeka na ponowną aktywację. Testy `node tests/check-session.cjs` obejmują te przypadki i wygaśnięcie sesji.

## Playlisty i limity

Test w `tests/check-room.py` zastępuje odpowiedzi HTTP Spotify. Wysyła podgląd przekraczający 128 KiB, a potem przez dwa gniazda sprawdza izolację, zapis w MongoDB, zmianę listy, odświeżenie na żądanie, automat i dodawanie zaznaczonych utworów. W środowisku testowym bez sekretów nie sprawdzisz uprawnień rzeczywistej aplikacji Spotify.

Opcjonalną parę kluczy Spotify dostają Lavalink i proces bota. Panel wysyła adres do bota i otrzymuje podgląd z krótkotrwałym identyfikatorem. Przy zatwierdzeniu przesyła identyfikator oraz opcjonalne indeksy. Zapis korzysta z dotychczasowych playlist online. Co 15 minut bot sprawdza, czy od ostatniej synchronizacji minęły 24 godziny. Nie pobiera ponownie każdej listy przy każdym otwarciu. Bot odczytuje `owner(id,display_name)` z metadanych Spotify i buduje adres profilu z identyfikatora. `importedByName` pochodzi ze zweryfikowanego członkostwa na Discordzie. Przy synchronizacji zmienia się właściciel w Spotify, jeśli zwrócono nowe dane. Nick osoby importującej pozostaje taki jak przy zapisie.

Każdy użytkownik ma dwie niezależne pule IPC po 500 punktów. Jedna obsługuje `getRecommendation` na stronie głównej i w widoku utworu. Druga obejmuje pozostałe operacje, w tym wyszukiwanie i sterowanie. Obie odnawiają się o 5 punktów na sekundę. Wyszukiwanie i rekomendacje kosztują po 5. Limity równoległych operacji pozostają niezależne.

Kod `IPC_REQUEST_RATE_LIMITED` wskazuje na limit lokalny, `SPOTIFY_IMPORT_RATE_LIMIT` na odpowiedź HTTP 429 podczas importu. Przy pierwszym kodzie bot przekazuje `error.retryAfterMs` dla `getRecommendation` i `initUser`. Panel ponawia taki odczyt raz z nowym identyfikatorem po podanym czasie (1–1000 ms) i 50 ms zapasu. Po drugiej odmowie lub braku poprawnej wskazówki pozostawia komunikat, identyfikator zdarzenia i przycisk. Nie ponawia automatycznie operacji zmieniających kolejkę.

## Konsola DJ

Panel przesyła `fadeMs` w jednym komunikacie `updateFilter` przy dodaniu, usunięciu lub wyłączeniu efektów. Brak pola i wartość zero zachowują natychmiastową zmianę. Ustawienie czasu dotyczy kolejnych poleceń z tej przeglądarki. Dźwięk jest wspólny dla kanału.

Bot przekazuje stan początkowy i docelowy do `filters.pluginFilters.vocardFx`. Rozszerzenie w pakiecie `vocard-prefetch.jar` przetwarza próbki przed kodowaniem. Przy Vaporwave i Nightcore stopniowo zmienia parametry tempa i wysokości dźwięku. Pozostałe efekty przechodzą między dwoma wariantami tego samego sygnału. Korektor pozostaje w Lavalinku. Gdy węzeł zgłasza `liveDsp`, bot pomija dodatkowe przewijanie. Wcześniejszy mechanizm pozostaje dla węzłów bez tej funkcji. Przy braku wtyczki bot wraca do zwykłej zmiany filtrów i zapisuje `AUDIO_EFFECT_FADE_UNAVAILABLE`.

Wtyczka [VocardLiveBuffer](../docker/prefetch/VocardLiveBuffer.java) oddziela źródłowy PCM od ustawień odtwarzacza. 401 ramek stereo po 20 ms zajmuje około 1,47 MiB danych na utwór. Przy starcie Koe pobiera do 30 pakietów jednocześnie, więc przygotowujemy 32 ramki albo czekamy do 120 ms od pierwszej. Później kolejka za efektami mieści dwie ramki. Tempo może zmieniać liczbę próbek. Przy zmianie ustawień zachowujemy stan konwertera, a na końcu utworu opróżniamy go przed wysłaniem znacznika końca. Przy równoczesnym zmniejszeniu tempa i wysokości w tym samym stosunku (0,5–1,0) działa interpolacja sinc. Niezależne zmiany obsługuje SoundTouch.

Testy `VocardLiveCheck` i `VocardShadowCheck` sprawdzają zakończenie, anulowanie, pozycję i przejęcie ścieżki. Do kontrolnego porównania w osobnym procesie Javy służy `-Dvocard.liveDsp=false`. W przypadku `DJ_LIVE_DSP_FAILED` odszukaj ID w logu Lavalinka, zanotuj wersję i efekt, po czym ponownie uruchom utwór. Nie dołączaj tokenów ani adresów strumieni.

Podczas budowy obrazu `VocardFxCheck` sprawdza wyniki przetwarzania próbek, czas, pozycję i zachowanie po przewinięciu. Do odsłuchu na Discordzie sprawdź oba kierunki przejścia, szybką zmianę presetu oraz zakończenie utworu. Potwierdzenie polecenia w panelu oznacza przyjęcie ustawień. Czas dotarcia dźwięku do słuchacza zależy też od buforów i sieci.

### Nakładanie utworów

Podczas nakładania dwóch ramek PCM mikser porównuje wartości bezwzględne obu kanałów w każdej parze próbek. Od 86% zakresu łagodnie ogranicza ich wspólny szczyt poniżej 96% przed kodowaniem Opus. Nie dodaje bufora. Test `VocardCrossfadeCheck` sprawdza głośne i ciche ścieżki z efektami oraz równowagę stereo.

Lokalny węzeł ogłasza `crossfade` przez `/v4/vocard/capabilities`. Przy braku obsługi panel opisuje sekwencyjne wyciszenie i wejście. W automacie bot zaczyna przygotowanie następnego utworu na sekundę przed planowanym miksem. Przy ręcznym starcie czeka na gotowość źródła. Gdy w kolejce brakuje następnego utworu, nadal można zapisać ustawienia automatu.

Wtyczka wykorzystuje bufor przygotowanego utworu B. Rozgrzewa dekoder A i enkoder wyjścia poprzednimi pakietami. Dla każdej próbki pozycji t od 0 do 1 stosuje wzmocnienia `cos(πt/2)` oraz `sin(πt/2)`, sumuje kanały i ogranicza wynik do zakresu PCM. Długość wynika z ustawienia i pozostałego czasu A przy bieżącym tempie. Zegar liczy przetworzone ramki 20 ms. Po miksie przejęcie B zachowuje jego odtwarzacz i pozycję. Kodowanie wspólnego wyjścia trwa do końca przejętego utworu lub następnej zmiany. W trybie natywnym utwory z markerem końca oraz B z przesuniętym startem są wykluczone.

Podczas przewijania można przygotować następny utwór. W trybie live DSP mikser czeka, aż odtwarzacz odbierze pierwszą ramkę z nowej pozycji. Samo uzupełnienie bufora źródła nie aktualizuje zegara odtwarzacza. Mikser oblicza dostępny czas przejścia po odczycie nowej ramki. Wątek renderujący utrzymuje jeden koder Opus do końca utworu. Po przewinięciu przywraca wzmocnienie na pierwszych 96 próbkach stereo (2 ms przy 48 kHz), bez dodatkowej ramki i bez zmiany docelowej głośności. Kolejne przewinięcie w trakcie już aktywnego miksu anuluje go. W razie błędu wtyczka wysyła kod i identyfikator w nagłówkach `X-Vocard-Error` i `X-Vocard-Incident`. W raporcie szukaj `DJ_TRANSITION_FAILED`, pól `stage`, `engine_code` i identyfikatora UUID bez myślników.

Podczas miksu bot odczytuje postęp co około 100 ms. Panel dostaje krótką korektę zegara co około 300 ms oraz po zatrzymaniu i wznowieniu. Wskaźnik może wyprzedzić ostatnie potwierdzenie o najwyżej 450 ms. Wykres przedstawia względną moc obu torów wynikającą ze wzmocnienia w mikserze. Obwiednie cos² i sin² odpowiadają kwadratom współczynników amplitudy w `VocardCrossfadePcm`. Po rozpoczęciu miksu obowiązuje czas podany przez silnik, także przy wyłączonej automatyce. Starsze węzły realizują osobne wygaszenie i wejście. Bufor wysyłki, sieć i klient Discorda mogą opóźniać odsłuch. Test `VocardCrossfadeCheck` obejmuje sygnał, czas, zmianę tempa, przerwy strumieni i przekazanie odtwarzania.

## Publikacja

Pisz tytuł każdego wydania w GitHub Releases po angielsku. W opisie wydania i w [historii zmian](../CHANGELOG.md) umieść najpierw sekcję **English**, a pod nią równoważną sekcję **Polski**. W obu językach podaj pełną listę zmian, ograniczenia i instrukcje aktualizacji. W obu sekcjach dołącz odnośniki do źródeł i właściwej dokumentacji dla danego wydania. Funkcje dostępne tylko lokalnie opisuj w podglądzie lokalnym.

[GitHub Actions](../.github/workflows/image.yml) buduje obraz i wykonuje testy. Pull request nie publikuje obrazu. Po pomyślnym przebiegu na `main` do GitHub Container Registry trafia obraz z tagiem SHA, a bieżący commit dostaje także `latest`. Publikacja korzysta z tymczasowego tokenu GitHub Actions, bez kluczy administratora serwera Discord.

### Kodowanie z libopus 1.6.1

Etap `opus-build` weryfikuje sumę źródeł Xiph i łączy bibliotekę statycznie z modułem JNI. Etap `patched` podmienia w JAR powiązania Opus, zachowując oryginalny connector dla pozostałych formatów. [Test](../tests/OpusCheck.java) sprawdza stereo 48 kHz, granice buforów i wersję biblioteki w dwóch kolejnościach ładowania modułów. Przy aktualizacji Lavaplayer sprawdź zgodność klas w `docker/opus` i telemetrii z nowym interfejsem.

### Wysyłka głosu na Linuksie

Koe 3.2.0 przygotowuje zaszyfrowane pakiety. Zmiany w `PatchAudioTelemetry` wiążą pracę pomocnika z cyklem połączenia głosowego. `VocardSender` przekazuje binarne pakiety i adres docelowy przez anonimowy potok. Limit 30 ramek po 20 ms obejmuje cały tor do potwierdzenia wyniku `sendto`. Pomocnik działa z uprawnieniami Lavalinka, z pustym środowiskiem i bez portu sterowania. Zegar monotoniczny wyznacza odstępy. Po spóźnieniu pojedynczy odstęp można skrócić o najwyżej 2 ms według zegara nadajnika. Odbiorca może zmierzyć inne odstępy.

Brak procesu, zamknięty potok, trzy kolejne błędy wysyłki lub zanik potwierdzeń (600 ms po gotowości, 2 s na rozruch) przełączają połączenie na Koe. Niepewne pakiety mogą wtedy przepaść, aby uniknąć powtórzeń. Kolejne połączenie ponawia próbę. Do porównań przy bezpośrednim uruchomieniu Javy służy `-Dvocard.udp.legacy=true`. Nie zmieniaj ustawień serwera do testów lokalnych.

W JSONL `pacer_active` wskazuje okno z aktywnością potwierdzeń, `pacer_sent` i `pacer_send_errors` podają lokalne wyniki wysyłki odczytane w tym oknie, a `pacer_fallbacks` zlicza przełączenia. Po postoju JVM potwierdzenia mogą pojawić się w kolejnym oknie. Nie interpretuj ich czasu jako czasu wysyłki ani potwierdzenia odsłuchu.

Koe po pustym odczycie w trakcie transmisji zwykle wstawia pięć ramek ciszy. Przy ciągłym odtwarzaniu tego samego utworu, odczycie krótszym niż 20 ms i zapasie co najmniej ośmiu pakietów w nadajniku ponawiamy odczyt przy kolejnym wywołaniu bez przesuwania zegara RTP. Pauza, zatrzymanie i mały zapas zachowują domyślne działanie Koe. W `AUDIO_LIVE` pole `koe_deferred_misses` liczy odroczone odczyty, a `koe_silence_frames` wygenerowane ramki ciszy. Żaden z tych liczników nie mierzy strat u słuchacza.

Pole `dj_transition` w ustawieniach serwera Discord przechowuje stan i czas automatycznego przejścia. Samo włączenie tej opcji nie uruchamia wyciszenia bez kolejnego utworu. Gdy po błędzie źródła YouTube odtwarzanie kończy się co najmniej 10 s przed planowanym końcem, bot może raz wznowić przewijalne nagranie od ostatniej zgłoszonej pozycji. Zdarzenie `AUDIO_SOURCE_RECOVERY` zawiera wynik próby. Do powiązania go z wcześniejszym wyjątkiem i końcem utworu służy pole `playback`.

Testy procesu w Linuksie wykonaj z katalogu repozytorium. Testy integracji Java i przełączenia na Koe wykonuje także budowa obrazu.

```sh
cc -std=c11 -O2 -Wall -Wextra -Werror -o /tmp/vocard-udp docker/udp/pacer.c
python3 docker/udp/test_pacer.py /tmp/vocard-udp
```

Podczas porównania zachowaj źródło, głośność, filtry i ten sam kanał. AAC lub MP3 wymaga kodowania. Tor live DSP koduje także źródła Opus. Przekazywanie zgodnych pakietów bez ponownego kodowania jest możliwe tylko w starszym trybie. W diagnostyce porównaj czas kodowania, zapas ramek i najdłuższe przerwy UDP. Osobno zanotuj czas do pierwszego dźwięku oraz momenty zaniku podczas odtwarzania.

Własny fork publikuje do `ghcr.io/właściciel/repozytorium`. Zmień w pliku YAML nazwę obrazu na swoją, małymi literami. Przy pierwszym wydaniu sprawdź [widoczność pakietu](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility). Publiczny kod i publiczny obraz mają odrębne ustawienia.

## Co zachować przy zmianach

- Wtyczkę [vocard-prefetch](../docker/prefetch) kompiluje ten sam JDK 17 co czytnik SoundCloud. Wymaga API Lavalink 4.3.0 i klas wykonawczych Lavaplayer 2.2.7. Po zmianie wersji sprawdź start bez przygotowania, naturalny koniec i przejęcie, inny utwór, pauzę, zmianę głośności, przewijanie, filtr, błąd źródła i wygaśnięcie. Wtyczka przyjmuje wyłącznie lokalne, autoryzowane żądania istniejącego odtwarzacza. Ma miejsce na jedną pozycję. Wymaga 10 ramek w ciągu około 5 sekund i wygasza przygotowanie po 20 sekundach. Nie wystawiaj portu Lavalinka na zewnątrz.
- Diagnostyka łączy filtrowane zdarzenia CLI z ostatnią godziną próbek. Trzy trasy HTTP wymagają ważnej sesji i potwierdzonych uprawnień do zarządzania serwerem. Testuj także utratę roli i awarię Discorda. Skrypt Chart.js pochodzi z przypiętej paczki npm, po zmianie wersji sprawdź sumę archiwum i SRI w szablonie.
- W Lavalinku 4.3.0 liczniki `sent`, `nulled` i `deficit` w `AUDIO_FRAME_GAP` i `AUDIO_PLAYBACK_STATS` dotyczą poprzedniej pełnej minuty zegarowej. Czas wpisu wskazuje moment zapisu statystyk. Dodatni deficyt oznacza niedobór ramek, ujemny ich nadmiar. Nie przeliczaj go na długość pojedynczej przerwy. `discord_ping_ms` to ostatni dostępny pomiar opóźnienia połączenia głosowego. Do oceny rytmu wysyłki porównaj `gap_ms` w `AUDIO_UDP_GAP` z próbkami `AUDIO_LIVE`. Licznik kontenera obejmuje cały wychodzący ruch UDP. Do potwierdzenia przerwy w odsłuchu potrzebny jest pomiar u odbiorcy.
- `/api/audio-report` zwraca godzinę danych, `/download` pod tym samym adresem zwraca JSONL, a `/live` otwiera strumień SSE. Wyłącz buforowanie tej odpowiedzi w dodatkowym proxy. Sesja jest sprawdzana przed wysyłką każdej partii, a uprawnienia w Discordzie co 30 sekund. Pierwsze 15 sekund powtórki pokrywa buforowanie początkowej odpowiedzi. Po ponownym połączeniu panel uzupełnia historię.
- [Instrumentacja JVM](../docker/telemetry) wymaga przypiętych wersji klas. Po zmianie zależności sprawdź miejsca wstrzyknięcia liczników i przetestuj odbiór Opus z kodowaniem i bez, brak danych oraz przejęcie przygotowanego utworu. Czas kodowania obejmuje wywołania JNI Opus, bez całkowitego czasu dekodowania i filtrów. Ramki do Koe są liczone przed szyfrowaniem i wysyłką. Odczyty rozpoznanych odpowiedzi HTTP nie obejmują wszystkich protokołów. Bufor odpowiada stanowi kolejki ramek odtwarzacza.
- Nazwy z końcówką `_bps` w `AUDIO_LIVE` oznaczają bajty/s. Panel przelicza je na kB/s. Pola `engine_age_ms` i `interval_ms` opisują okno JVM. Próbki i zdarzenia nie są zsynchronizowane co do milisekundy. Czas CPU kontenera odnosi się do jednego rdzenia, odczyt zasobów wymaga cgroup v2. Wersjonuj format pliku przy zmianie listy pól w [audio_live.py](../src/bot/audio_live.py).
- Dostarczaj źródła panelu wraz z instrukcjami odtworzenia obrazu. Reguły `.dockerignore` kontrolują też wejście do `/source.zip`. Nowe pliki wymagane do budowania trzeba włączyć jawnie.
- Zależności Pythona mają przypięte sumy w obu plikach `requirements.lock`. Sprawdzaj źródła, wersje i sumy przed aktualizacją.
- Dla nowego wydania modułu YouTube zweryfikuj źródłowy obraz amd64 i zaktualizuj w `docker/cipher.py` sumy SHA-256 oraz rozmiary skompresowanej warstwy i pliku `app/server`.
- Etap `soundcloud` kompiluje czytnik HLS AAC z [docker/soundcloud](../docker/soundcloud) dla Lavaplayer 2.2.7 i dodaje klasy do `BOOT-INF/classes` w Lavalinku 4.3.0. Zmiana wersji wymaga porównania klas z upstreamem. Usuń lokalne nadpisanie, gdy upstream obsłuży te formaty. Test [SoundCloudCheck](../tests/SoundCloudCheck.java) sprawdza wybór formatów i adresy CDN podczas budowania. Osobno sprawdź odtwarzanie publicznego MP3 oraz AAC przez kilka segmentów i po przewinięciu.
- Nie publikuj kopii bazy, danych OAuth, pliku `vocard.env` ani logów. Konfigurację sprawdzaj przez `docker compose config --quiet`, ponieważ pełny wynik może zawierać sekrety.
- Używaj pojedynczej repliki. Nadzorca zatrzymuje procesy, kiedy jeden z nich zakończy się nieoczekiwanie. Docker może wtedy uruchomić całą usługę ponownie. Sam stan `unhealthy` nie gwarantuje restartu.
