# Release notes / Zmiany w tym forku

## 1.5.0 · 2026-12-26

### English

- **Radio** now includes 38 stations and channels. Browse 16 from Poland, 15 from the United States and seven from Belgium, France and Germany. Search by station, country or genre.
- **Server → your server → Manage radio stations** and **Radio → Import stations** open the same editor. The owner or a Discord administrator can add individual public HTTPS MP3 stations, import JSON or M3U lists, remove entries and export a copy.
- Saving updates connected dashboards without restarting playback. Vocard checks for concurrent edits and stores the list in the audio service's existing `/config/radio.json`. A configured `VOCARD_RADIO_URLS` still takes precedence.
- **Audio diagnostics** now links to a [public issue form](https://github.com/olywas/vocard/issues/new?template=audio.yml) for reporting playback problems. Share only redacted measurements.
- The [English guide](https://github.com/olywas/vocard#readme) shows playlist imports, radio and the EQ in motion and explains how the audio engine changed.

Keep the current YAML and storage. Pull `ghcr.io/olywas/vocard:latest` and recreate both services together for a split installation. [Station formats and limits](https://github.com/olywas/vocard/blob/v1.5.0/docs/radio.md)

### Polski

- **Radio** zawiera 38 stacji i kanałów. Jest 16 z Polski, 15 z USA i 7 z Belgii, Francji i Niemiec. Możesz wyszukiwać po nazwie, kraju lub gatunku.
- Właściciel serwera i administratorzy Discorda mogą dodawać własne stacje w **Serwer → wybrany serwer → Zarządzaj stacjami radiowymi** lub **Radio → Importuj stacje**. Dodasz jeden publiczny strumień MP3 przez HTTPS albo całą listę JSON lub M3U.
- Zapis odświeża listę w otwartych panelach bez restartu. Bot wykrywa równoczesne zmiany i zapisuje listę w `/config/radio.json`. Ręczna lista `VOCARD_RADIO_URLS` zachowuje pierwszeństwo.
- Pod wykresami znajdziesz [formularz zgłoszenia problemu z dźwiękiem](https://github.com/olywas/vocard/issues/new?template=audio.yml). Zgłoszenie jest publiczne. Wklej tylko wybrane pomiary po usunięciu prywatnych danych.
- README pokazuje na animacjach import playlisty Spotify, radio i korektor. Opisuje też zmiany silnika dźwięku.

Zostaw dotychczasowy YAML i katalog danych. Pobierz `ghcr.io/olywas/vocard:latest` i przy układzie z dwoma kontenerami odtwórz oba z tego samego obrazu.

## 1.4.3 · 2026-12-16

### English

- Seeking no longer restarts a Nightcore fade that has already finished. A fade still in progress keeps its position, including when you seek near the end of a buffered track.
- When a music frame is briefly unavailable and the sender still has enough audio queued, it retries before inserting silence. Audio diagnostics now chart deferred reads and silence frames separately.
- Automatic transitions remember the on/off setting and duration for each Discord server. The last track keeps playing when there is no next track or the next track is removed.
- If a seekable YouTube track ends at least 10 seconds early after a source error, Vocard can retry once from the last reported position. The audio report records the result.
- Removed duplicate copy and open buttons from the dashboard. Linked titles and the original Copy link menu item remain available.

Keep your current TrueNAS YAML and data. Pull `ghcr.io/olywas/vocard:latest` and recreate both services together if you use the split setup.

### Polski

- Przewijanie nie włącza ponownie wygaszonego Nightcore. Trwająca zmiana efektu zachowuje swój postęp, również przy przewijaniu końcówki utworu.
- Gdy na chwilę brakuje ramki muzyki, a nadajnik ma wystarczający zapas dźwięku, ponawia odczyt przed wstawieniem ciszy. W diagnostyce osobno widać odroczone odczyty i wstawione ramki ciszy.
- Bot zapamiętuje włączenie i czas przejścia dla każdego serwera Discord. Ostatni utwór gra dalej, gdy brakuje następnego lub ktoś usunie go z kolejki.
- Jeśli po błędzie źródła przewijalny utwór z YouTube zakończy się co najmniej 10 sekund za wcześnie, bot może raz wznowić go od ostatniej zgłoszonej pozycji. Wynik próby trafia do raportu audio.
- Z panelu zniknęły powielone przyciski kopiowania i otwierania utworów. Nadal można klikać tytuły i korzystać z opcji „Kopiuj link” w menu.

Zachowaj dotychczasowy YAML i dane na TrueNAS. Pobierz `ghcr.io/olywas/vocard:latest`. Jeśli korzystasz z dwóch usług, odtwórz oba kontenery razem.

## 1.4.2 · 2026-12-15

### English

- Fixed a startup loop on TrueNAS when new files inherit group access and requesting `0600` yields `0700`. Audio checks the actual permissions before writing keys. The dashboard can read owner-only keys immediately.
- Compact audio reports and JVM diagnostics handle inherited permissions. If a new key file cannot be secured, audio reports `RUNTIME_LINK_TEMP_PERMISSIONS` and keeps the previous file.
- Keep your existing 1.4.1 Compose settings and data. Pull the new image and recreate both services together. For new installations the [two-service template](https://github.com/olywas/vocard/releases/download/v1.4.2/compose.truenas.split.yaml) lists audio first, with one mount per service and explicit fields.

### Polski

- Naprawiono pętlę startową na TrueNAS, gdy pliki dziedziczą dostęp grupy, a po ustawieniu `0600` system zwraca `0700`. Audio sprawdza wynik przed zapisem kluczy. Panel od razu odczytuje klucze dostępne wyłącznie dla właściciela.
- Raporty audio i pomiary Javy w trybie compact uwzględniają dziedziczenie uprawnień. Gdy nie da się zabezpieczyć nowego pliku kluczy, audio zgłasza `RUNTIME_LINK_TEMP_PERMISSIONS` i zachowuje poprzedni plik.
- Zachowaj YAML i dane z 1.4.1. Pobierz obraz i odtwórz oba kontenery razem. [Szablon dla nowych instalacji](https://github.com/olywas/vocard/releases/download/v1.4.2/compose.truenas.split.yaml) zaczyna się od audio i zawiera po jednym mapowaniu na usługę oraz osobne pola ustawień.

## 1.4.1 · 2026-12-15

### English

- The [two-service TrueNAS template](https://github.com/olywas/vocard/releases/download/v1.4.1/compose.truenas.split.yaml) now has one directory mount per service. Set the domain, Discord application ID and server ID once. The existing single-service and 1.4.0 split configurations still work.
- Audio keeps its data directory. The dashboard reads only the `web` subdirectory containing session and IPC keys, audio reports and JVM diagnostics. Its mount is read-only.
- Before switching, save your old settings and report, stop the app and back up the entire data directory. Create `web` inside it with owner `568:568` and mode `0700`. Keep the bot token and optional Spotify or radio settings on the audio side. The Discord OAuth secret belongs in web. [Migration and rollback](https://github.com/olywas/vocard/blob/v1.4.1/README.md#truenas-z-osobnym-panelem-i-audio).

### Polski

- [Szablon dwóch usług na TrueNAS](https://github.com/olywas/vocard/releases/download/v1.4.1/compose.truenas.split.yaml) ma po jednym mapowaniu katalogu na usługę. Domenę, ID aplikacji i serwera Discord wpisujesz raz. Wcześniejsze konfiguracje z jednym kontenerem oraz z dwiema usługami z wersji 1.4.0 nadal działają.
- Audio zachowuje dotychczasowy katalog danych. Panel może tylko odczytać podfolder `web` z kluczami sesji i komunikacji, raportami audio oraz diagnostyką Javy.
- Przed zmianą zachowaj ustawienia i raport, zatrzymaj aplikację i wykonaj kopię całego katalogu danych. W nim utwórz folder `web` z właścicielem `568:568` i prawami `0700`. Token bota oraz opcjonalne ustawienia Spotify i radia zostają po stronie audio. Sekret OAuth Discorda wpisz w web. [Migracja i powrót](https://github.com/olywas/vocard/blob/v1.4.1/README.md#truenas-z-osobnym-panelem-i-audio).

## 1.4.0 · 2026-12-15

### English

- An optional two-service TrueNAS template runs the dashboard separately from the bot and audio engine. The dashboard can restart while the bot keeps playing. The existing single-service setup stays available.
- Only the audio service opens the database and owns the settings directory. The web service reads the shared session keys and audio reports through read-only volumes.
- The bot sends updates to the dashboard through a bounded queue. If web stops reading, the bot can continue playback and reconnect. A dashboard restart requires a fresh web session.
- Minimizing the browser or switching tabs keeps the dashboard connected. The old 30-second timer reset the player view and reloaded the queue when you returned.
- If the connection drops in the background, the dashboard retries on return. A pending retry in a hidden tab can no longer displace the active tab. Session expiry and Discord membership checks still apply.
- Seeking near the end of a track can now prepare the next track immediately. The crossfade starts from the first confirmed playback position after the seek and fits the time left. Audio reports include the stage and engine error code when available.
- Removed the extra copy button below the artist in Now Playing. The title still links to the source.
- Kept the Opus encoder running across seeks and eased in the first 2 ms of audio to reduce clicks on loud passages.

### Polski

- Opcjonalny szablon dla TrueNAS oddziela panel od bota i silnika audio. Panel można zrestartować podczas odtwarzania muzyki. Nadal można korzystać z jednej usługi.
- Tylko usługa audio otwiera bazę i zarządza katalogiem ustawień. Panel odczytuje współdzielone klucze sesji i raporty z wolumenów tylko do odczytu.
- Bot wysyła aktualizacje panelu przez kolejkę o ograniczonej pojemności. Jeśli panel przestanie odbierać dane, bot może kontynuować odtwarzanie i ponowić połączenie. Restart panelu wymaga odnowienia sesji WWW.
- Po zminimalizowaniu okna lub zmianie karty panel utrzymuje połączenie. Usunęliśmy licznik, który po 30 sekundach zerował widok odtwarzacza i wymuszał ponowne pobranie kolejki przy powrocie.
- Po utracie połączenia w tle panel wznawia je po powrocie. Ukryta karta nie przejmuje już połączenia aktywnej karty przez zaplanowaną wcześniej próbę. Nadal obowiązują termin ważności sesji i kontrola członkostwa na Discordzie.
- Podczas przewijania do końcówki utworu bot może już przygotowywać kolejny. Miks czeka na potwierdzenie nowej pozycji i trwa najwyżej tyle, ile pozostało do końca utworu. Raport audio zapisuje etap i dostępny kod błędu silnika.
- Usunęliśmy przycisk kopiowania spod wykonawcy w sekcji „Teraz gra”. Tytuł nadal prowadzi do źródła.
- Po przewinięciu zachowujemy stan kodera Opus i łagodnie wprowadzamy pierwsze 2 ms dźwięku, żeby ograniczyć trzaski w głośnych fragmentach.

## 1.3.1 · 2026-12-15

### English

- Volume changes now ramp over 60 ms after the music buffer. Moving the slider no longer requires rebuilding seconds of encoded audio. Repeated settings can reuse a confirmed state within the same session.
- Changing an effect on the bundled audio engine no longer seeks the track. Radio uses the same controls. The 600 ms voice queue and the listener’s connection still affect when a change becomes audible.
- Vaporwave now slows down speed and pitch together with a continuous resampling clock. Independent tempo and pitch controls still use SoundTouch. The renderer preserves effect state across ramps and drains the tail of short tracks.
- Voice startup prepares the initial packet burst before switching to a two-frame rendering queue. The player releases the previous buffer once the next track takes over.

**Trade-off** — The live controls use PCM and encode to Opus even at 100% volume. That costs extra CPU for compatible Opus sources. Eight seconds of stereo PCM use about 1.5 MiB per track, plus processing overhead.

### Polski

- Zmiana głośności trwa 60 ms i odbywa się za buforem muzyki. Przesunięcie suwaka nie wymaga ponownego kodowania kilku sekund nagrania. Bot pomija powtórzone ustawienia potwierdzone w tej samej sesji.
- Zmiana efektu we wbudowanym silniku nie przewija już utworu. Te same ustawienia działają w radiu. Na czas reakcji nadal wpływają kolejka głosowa 600 ms i połączenie słuchacza.
- Vaporwave zmienia tempo i wysokość dźwięku razem, zachowując ciągłość próbek. Niezależne zmiany tempa i tonacji nadal obsługuje SoundTouch. Silnik zachowuje stan efektów przy przejściach i odtwarza końcówki krótkich nagrań.
- Przy starcie silnik przygotowuje pierwszą serię pakietów, a później zachowuje dwie gotowe ramki za efektami. Zwalnia poprzedni bufor, gdy kolejny utwór przejmuje odtwarzanie.

**Koszt zmiany** — Silnik używa PCM i koduje do Opus również przy 100% głośności. Przy zgodnych źródłach Opus wymaga to dodatkowej pracy procesora. Osiem sekund stereo w buforze PCM zajmuje około 1,5 MiB na utwór, poza pamięcią potrzebną do przetwarzania.

## 1.3.0 · 2026-12-15

### English

- Voice delivery now runs in a separate Linux process. It waits 30 ms at startup, then sends prepared packets every 20 ms while the 600 ms queue has data. Short pauses in Java can pass without interrupting playback. If the sender fails, Vocard switches back to Koe.
- The dashboard and nginx run at a lower CPU priority than voice playback. nginx serves public assets directly and lets browsers reuse versioned files for seven days. Reopening Home can reuse successful recommendations for the same track for two minutes.
- A stereo peak limiter reduces clipping when two loud tracks overlap, including mixes with effects. It leaves single tracks and quiet samples unchanged.
- The DJ console mixes eligible queued tracks for 1–12 seconds. Preview the transition with an empty queue, adjust the overlap in 0.01-second steps, or start a mix manually. With automation off, the preview shows a cut. The controls adapt to narrow screens.
- All nine effects and OFF fit without scrolling inside the effects panel. Effect fade-in, fade-out, tempo and pitch each have a separate 0–5 second control. Zero applies a change immediately.
- Radio shows the current title and artist when available. Choose the title to search YouTube. Recent radio songs appear only during radio playback. Skipping a station can reuse the first queued song if it is ready.
- Open supported source links from the player, search results and listening history. In the queue, the trash button removes one occurrence, even for duplicates. Source and copy actions are in the three-dot menu.
- Spotify imports show the Discord importer and, when available, the Spotify owner. Larger checkboxes highlight selected rows. “Add selected to queue” shows the count. Manual and daily sync preserve selections for tracks still present.
- The bot leaves after one full minute without human listeners, including in 24/7 mode. Returning before the timer expires cancels the disconnect.
- `/ping` separates bot and voice gateway latency and shows the channel’s region setting. Audio charts align measurements to their sampling windows. The JSONL report adds sender activity, local send errors, fallback events and Linux scheduling data when available.

**Limits.** The new sender was tested with an isolated voice simulator. Network loss, a stalled host or an empty voice packet buffer can still interrupt audio. The report cannot confirm what listeners heard. Live streams and tracks with incompatible start or end markers cannot overlap. Older audio nodes use sequential fades.

**Update.** Save the audio report, pull `ghcr.io/olywas/vocard:latest` and recreate the container with your existing `/config` mount. If you use the beta channel, switch the image to `latest` to follow stable updates. No new credentials are required.

[Source](https://github.com/olywas/vocard/tree/v1.3.0) · [Installation](https://github.com/olywas/vocard/blob/v1.3.0/README.md) · [Tests](https://github.com/olywas/vocard/blob/v1.3.0/docs/development.md)

### Polski

- Osobny proces w Linuksie czeka przy starcie 30 ms, a potem wysyła przygotowane pakiety głosowe co 20 ms, dopóki ma zapas w kolejce o długości 600 ms. Dzięki temu krótkie pauzy Javy mogą pozostać niesłyszalne. Przy awarii nadajnika Vocard wraca do wysyłania przez Koe.
- Panel i nginx mają niższy priorytet procesora niż odtwarzanie. nginx podaje publiczne pliki bezpośrednio. Przeglądarka może korzystać z wersjonowanych plików przez siedem dni. Przy powrocie na stronę główną panel może przez dwie minuty użyć już pobranych rekomendacji dla danego utworu.
- Ogranicznik szczytów stereo łagodzi przesterowanie przy nakładaniu dwóch głośnych ścieżek, także z efektami. Zachowuje poziom pojedynczych utworów i cichych próbek.
- Konsola DJ nakłada na siebie utwory z kolejki przez 1–12 sekund. Przejście można podejrzeć przy pustej kolejce, ustawić czas z dokładnością do 0,01 s lub ręcznie rozpocząć miks. Po wyłączeniu automatu podgląd pokazuje cięcie. Układ dopasowuje się do węższych ekranów.
- W panelu efektów widać wszystkie dziewięć efektów i kafelek OFF bez przewijania. Osobne suwaki regulują czas wejścia i wyjścia efektu oraz zmianę tempa i tonacji w zakresie 0–5 s. Zero oznacza zmianę natychmiastową.
- Gdy radio podaje tytuł i wykonawcę, widać je w odtwarzaczu. Kliknięcie tytułu wyszukuje piosenkę na YouTube. Historia radiowa pojawia się tylko podczas słuchania stacji. Po pominięciu radia bot może wykorzystać wcześniej przygotowany pierwszy utwór z kolejki.
- Z odtwarzacza, wyników wyszukiwania i historii można przejść do dostępnego źródła utworu. Kosz w kolejce usuwa pojedynczą pozycję, także przy powtórzeniach. Link i kopiowanie są w menu z trzema kropkami.
- Przy imporcie ze Spotify widać, kto zaimportował playlistę na Discordzie i kto jest jej właścicielem w Spotify, jeśli dane są dostępne. Większe pola wyboru podświetlają wiersze, a przycisk „Dodaj zaznaczone do kolejki” pokazuje liczbę utworów. Ręczna i codzienna synchronizacja zachowują zaznaczenia dostępnych utworów.
- Bot opuszcza kanał po pełnej minucie bez słuchaczy, również w trybie 24/7. Powrót słuchacza przed upływem minuty anuluje odliczanie.
- `/ping` pokazuje osobno opóźnienie bramy bota i bramy głosowej oraz ustawiony region kanału. Wykresy uwzględniają czas wykonania pomiaru. Raport JSONL zawiera aktywność nadajnika, lokalne błędy wysyłki, przełączenia na Koe i dostępne dane o przydziale procesora w Linuksie.

**Ograniczenia.** Testy nadajnika przeprowadzono w izolowanym symulatorze połączenia głosowego. Utrata pakietów, zatrzymanie całego serwera lub brak przygotowanych pakietów głosowych nadal mogą przerwać dźwięk. Raport nie potwierdza odbioru u słuchacza. Miks pomija transmisje na żywo i utwory z niezgodnymi znacznikami początku lub końca. Starsze węzły audio wyciszają utwory po kolei.

**Aktualizacja.** Pobierz raport audio i obraz `ghcr.io/olywas/vocard:latest`, a następnie odtwórz kontener z dotychczasowym katalogiem `/config`. Aby przejść z bety na wydania stabilne, ustaw obraz z tagiem `latest`. Dotychczasowe dane logowania wystarczą.

[Kod źródłowy](https://github.com/olywas/vocard/tree/v1.3.0) · [Instalacja](https://github.com/olywas/vocard/blob/v1.3.0/README.md) · [Testy](https://github.com/olywas/vocard/blob/v1.3.0/docs/development.md)

## 1.3.0-beta.2 · Beta

### English

- Short Java pauses can now be covered by a separate Linux process that sends already prepared voice packets every 20 ms. The queue stays at 600 ms. The first transmission gets a 30 ms head start for buffering. If the sender fails, Vocard switches back to Koe.
- The audio report includes confirmed sends, send errors and fallback events. These are local measurements. A pause of the entire host or packet loss after transmission can still interrupt playback.
- `/ping` shows separate bot and voice gateway readings in milliseconds and the channel’s actual region setting, including Automatic. Removed the hard-coded US location.
- In Up next, use the trash button to remove one track. Open the three-dot menu to copy the song details or open and copy its source link when available. Moving or removing a repeated track now targets the selected occurrence.
- Linux audio reports can include a snapshot of the active UDP sender thread during a gap. This helps investigate stalls without changing playback or recording audio.
- The bot leaves voice after one full minute without people, even during playback or in 24/7 mode. Anyone returning cancels the countdown. The audio report lists the reason.
- The player bar shows the radio song and artist when available. Click the title to search YouTube. Radio history appears below the current song only while the station is playing.
- Preview the overlap between the current and next track even with an empty queue. Turning automatic transitions off shows a cut. Starting a real mix still requires two eligible tracks.
- Tempo and pitch have independent fade times from 0 to 5 seconds. Zero applies the change immediately.
- Playlists and the Spotify import dialog now say “Add selected to queue” and show the selection count.
- When the first eligible track is added to an empty queue during radio playback, Vocard can prepare it briefly. Skipping the station can reuse it without waiting for preparation. Stop still cancels it.
- Audio charts now place Lavalink measurements at the end of their own sampling window. On Linux, the JSONL report includes CPU time, run queue wait, scheduling slices and the measurement interval for the UDP sender pool when available. These counters do not measure reception on Discord.

### Polski

- Podczas krótkiej pauzy Javy osobny proces w Linuksie wysyła przygotowane wcześniej pakiety głosowe co 20 ms. Kolejka nadal mieści 600 ms dźwięku. Przy pierwszym starcie nadajnik czeka 30 ms na zebranie zapasu. W razie awarii bot wraca do wysyłania przez Koe.
- Raport audio zawiera potwierdzenia wysyłki, błędy i przełączenia na Koe. Pomiar kończy się na serwerze bota. Zatrzymanie całego serwera lub utrata pakietów po wysłaniu nadal mogą przerwać odsłuch.
- `/ping` pokazuje osobno opóźnienie bramy bota i bramy głosowej w milisekundach oraz ustawienie regionu kanału, w tym tryb automatyczny. Usunęliśmy wpisaną na stałe lokalizację w USA.
- W sekcji „Dalej w kolejce” kosz usuwa jeden utwór. Menu pod trzema kropkami pozwala skopiować dane utworu oraz otworzyć lub skopiować dostępny link. Przy powtórkach przenoszenie i usuwanie dotyczy wskazanej pozycji.
- W Linuksie raport audio może pokazać stan aktywnego wątku wysyłającego UDP podczas przerwy. Pomiar nie zmienia odtwarzania i nie nagrywa dźwięku.
- Bot opuszcza kanał po minucie bez ludzi, także podczas odtwarzania i w trybie 24/7. Powrót słuchacza anuluje odliczanie. Raport audio pokazuje przyczynę rozłączenia.
- Gdy radio podaje tytuł i wykonawcę, widać je na pasku odtwarzania. Kliknięcie tytułu wyszukuje piosenkę na YouTube. Historia pojawia się pod bieżącą piosenką tylko wtedy, gdy radio gra.
- Podgląd pokazuje nakładanie obecnego i następnego utworu także przy pustej kolejce. Po wyłączeniu automatycznych przejść widać cięcie. Do uruchomienia miksu nadal potrzeba dwóch utworów, które można miksować.
- Tempo i tonacja mają niezależne czasy płynnej zmiany od 0 do 5 sekund. Zero oznacza zmianę od razu.
- Na playliście i przy imporcie ze Spotify przycisk „Dodaj zaznaczone do kolejki” pokazuje liczbę wybranych utworów.
- Po dodaniu pierwszego utworu do pustej kolejki podczas słuchania radia Vocard może go wstępnie przygotować. Pominięcie stacji wykorzysta gotowy utwór, jeśli jest dostępny. Zatrzymanie odtwarzania nadal anuluje przygotowanie.
- Wykresy przypisują pomiary Lavalinka do końca właściwego przedziału. W Linuksie raport JSONL zawiera dostępne pomiary czasu pracy i oczekiwania na procesor, liczby przydziałów procesora i długości pomiaru dla wątków wysyłających UDP. Dane te nie mierzą odbioru na Discordzie.

## 1.3.0-beta.1 · 2026-12-14

### English

- When a station provides song information, the player shows the artist and title. In the queue’s Now Playing section, copy both with one click or select the title to search YouTube. Queue history keeps up to 12 recent radio songs for the current player session.
- The bottom player bar now shows a single link to the current track on YouTube, YouTube Music, Spotify, SoundCloud, Bandcamp, Vimeo or Niconico. It can also show a direct MP3 link supplied by the source. The link opens in a new tab and disappears when no suitable address is available.
- Open the original YouTube video or Spotify track from search results, the queue or recently played tracks. Following a link leaves playback unchanged.
- The DJ console now mixes two queued tracks at once on the bundled audio engine. Set the overlap from 1 to 12 seconds in 0.01-second steps. The graph shows each track’s share of the mix as you adjust the duration. With automation off, the lines stay separate until you start a manual mix. A late start shortens the overlap to the time left in the outgoing track.
- You can turn on automatic transitions before adding a second track. The manual button stays visible when the graph is collapsed and explains what is missing. Live streams, tracks with an end marker and incoming tracks with a start offset are excluded. Older audio nodes retain sequential fades.
- OFF and all nine effects fit in two rows on a wide console. On smaller screens the tiles wrap without a separate scrollbar. Set effect fade-in and fade-out separately from 0 to 5 seconds. Zero applies the change immediately.
- Spotify playlists now show who imported them on Discord and who owns them on Spotify when available. Choose tracks using the larger checkboxes and highlighted rows. The centered queue button shows how many you selected and confirms the result. Manual and daily sync keep selections for tracks still on the list.
- The DJ controls now fit between the navigation and the queue on narrower screens.

**Testing this beta.** Listen for a brief dip at the start of a mix. One earlier local test caught a quieter 20 ms frame. The final local run passed. Playback in a real Discord channel and imports with live Spotify accounts still need testing. This beta keeps the existing dashboard session limit.

**Update and rollback.** Save the audio report before replacing the container. In your existing TrueNAS app, set only the image to `ghcr.io/olywas/vocard:1.3.0-beta.1` and redeploy with the same `/config` mount. Use `ghcr.io/olywas/vocard:beta` to follow future betas. Switch back to `ghcr.io/olywas/vocard:latest` and redeploy to return to the stable channel.

[Source code](https://github.com/olywas/vocard/tree/v1.3.0-beta.1) · [Installation](https://github.com/olywas/vocard/blob/v1.3.0-beta.1/README.md) · [Tests](https://github.com/olywas/vocard/blob/v1.3.0-beta.1/docs/development.md)

### Polski

- Gdy stacja podaje dane piosenki, w odtwarzaczu widać wykonawcę i tytuł. W sekcji „Teraz gra” w kolejce możesz je skopiować lub kliknąć tytuł, żeby wyszukać nagranie na YouTube. Historia kolejki pokazuje do 12 ostatnich piosenek radiowych z bieżącej sesji odtwarzacza.
- Dolny pasek pokazuje jeden link do bieżącego utworu na YouTube, YouTube Music, Spotify, SoundCloud, Bandcamp, Vimeo lub Niconico. Może też pokazać bezpośredni adres pliku MP3 przekazany przez źródło. Link otwiera się w nowej karcie i znika przy braku odpowiedniego adresu.
- Z wyników wyszukiwania, kolejki i ostatnio granych utworów możesz otworzyć oryginalny film na YouTube lub utwór w Spotify. Kliknięcie odnośnika nie zmienia odtwarzania.
- Wbudowany silnik miksuje dwa utwory z kolejki jednocześnie. Czas nakładania można ustawić od 1 do 12 s z dokładnością do 0,01 s. Wykres pokazuje udział obu ścieżek w miksie i reaguje na przesunięcie suwaka. Po wyłączeniu automatyki linie pozostają rozdzielone do chwili ręcznego uruchomienia miksu. Przy późnym starcie silnik skraca nakładanie do czasu, który pozostał do końca utworu.
- Automatykę można włączyć przed dodaniem następnego utworu. Przycisk „Przejdź teraz” pozostaje widoczny po zwinięciu wykresu. Panel wyjaśnia, co blokuje miks. Wyłączone są transmisje na żywo, utwory z wyznaczonym końcem i kolejny utwór z przesuniętym początkiem. Starsze węzły zachowują przejście sekwencyjne.
- Na playlistach Spotify widać osobno nick osoby importującej z Discorda i właściciela na Spotify, jeśli dane są dostępne. Większe pola wyboru podświetlają całe wiersze. Przycisk pośrodku pokazuje liczbę wybranych utworów i potwierdza wynik. Ręczna i codzienna synchronizacja zachowują zaznaczenie utworów, które nadal są na liście.
- OFF i dziewięć efektów mieszczą się w dwóch rzędach na szerokiej konsoli. Na telefonie kafelki zawijają się bez osobnego przewijania. Wejście i wyjście efektu mają osobne suwaki od 0 do 5 s. Zero oznacza zmianę natychmiastową.
- Konsola mieści się między menu i kolejką także na węższych ekranach.

**Testy bety.** Zwróć uwagę na głośność na początku miksu. W jednej z wcześniejszych prób lokalnych pojedyncza ramka 20 ms była cichsza. Ostatnia próba przeszła pomyślnie. Pozostaje odsłuch na kanale Discorda i sprawdzenie importu na rzeczywistych kontach Spotify. Limit czasu sesji panelu pozostaje bez zmian.

**Aktualizacja i powrót.** Przed wymianą kontenera pobierz raport audio. W obecnej aplikacji TrueNAS zmień tylko obraz na `ghcr.io/olywas/vocard:1.3.0-beta.1` i wdróż aplikację ponownie z tym samym katalogiem `/config`. Aby pobierać kolejne bety, użyj `ghcr.io/olywas/vocard:beta`. Powrót do stabilnego kanału wymaga ustawienia `ghcr.io/olywas/vocard:latest` i ponownego wdrożenia.

[Kod źródłowy](https://github.com/olywas/vocard/tree/v1.3.0-beta.1) · [Instalacja](https://github.com/olywas/vocard/blob/v1.3.0-beta.1/README.md) · [Testy](https://github.com/olywas/vocard/blob/v1.3.0-beta.1/docs/development.md)

## 1.2.0 · 14 grudnia 2026

### English

- The bot keeps up to 256 user profiles in memory and checks for idle copies every minute. After five minutes of inactivity, the next cleanup releases the cached copy. Saved playlists, history and settings stay in MongoDB.
- Dashboard tabs share diagnostic reads. The dashboard releases completed results automatically and keeps up to ten pending notifications, prioritizing errors.
- Download the audio report to compare memory use by service, file cache and system memory limits during playback and at rest. The new `AUDIO_MEMORY` entries appear about every 30 seconds when counters are available. No Compose changes are required.
- The player now shows the current volume as a percentage beside the slider. A longer slider on larger screens makes it easier to pick a precise level. Use the arrow keys to adjust it by one percentage point.
- Audio diagnostics now show frame counts for the previous full minute and label Discord voice ping separately. The report also identifies the component and processing stage for frame statistics.
- Today's picks and similar tracks have a separate allowance for each listener. Frequent searches leave it untouched. When history or recommendations hit a temporary limit, the dashboard retries the read once after the delay supplied by the bot. If it still fails, you can select “Try again”.
- Open **DJ Console** and drag the tempo or pitch number left or right. Use the buttons or arrow keys for fine adjustments. Press A, B or C to save a cue and press it again to jump back. Cues clear on track change.
- Hold the highlighted rim to stop the sound, then turn the record forward or backward. Scratch follows your hand using the playing song. In Slip mode the song keeps its place in the set and blends back in over 80 ms when you let go. Drag the center label to seek. Live radio cannot be scratched.
- Scratch controls use a separate queue. Releasing the record takes priority over stale moves. The player returns to the song automatically after 300 ms without a control update. Discord playback still depends on the voice buffer and network.
- On nodes without scratch support, the browser provides a local sound and the rim seeks on release.
- Audio diagnostics separate bot gateway latency from voice latency. **More measurements** shows how often the sender runs, where frames wait, and how much space remains in the UDP queue. The one-hour report includes these measurements.
- Choose separate **Fade in** and **Fade out** times for effects, from **Immediately** to 5 s. Both default to 1 s. The browser remembers them per account. Switching between mutually exclusive effects uses the longer time.
- Vaporwave and Nightcore gradually change tempo and pitch. Turning the effect off restores your manual settings. Selecting either effect replaces the other.
- Rotation and 8D replace each other. We fixed the karaoke, low-pass and distortion settings. Changes made while paused take effect immediately.
- Changing effects mid-fade reuses the mix already reached in the audio stream when the same processing chain is available. Tremolo and rotation keep their phase. The playback buffer can delay what listeners hear.
- Choose Flat or one of six calculated EQ profiles. The curve shows the filter response in dB across 20 Hz to 20 kHz. Hover over the curve or focus a band for its value. Profiles cut surrounding frequencies, so playback can sound quieter. Loud peaks and manual boosts can still clip.
- The three knobs now preserve individual band settings. Moving a knob back from its limit restores the original contour in the same session, unless someone has edited those bands.
- Turn the three EQ knobs by their rims or drag from the center. The pointers follow your hand and share settings with the 15 bands. Move and resize blocks in layout editing mode or restore the default layout. The browser saves a separate layout for each account.
- Expand the transition graph to follow the playhead across the two curves. The player fades one track out, then fades the next one in. The two tracks do not overlap. This requires another track in the queue and is unavailable for live radio.

**Update** — Pull `ghcr.io/olywas/vocard:latest`, recreate the container with the same `/config` mount, then refresh open tabs. No YAML changes are needed. The sender buffer remains at 600 ms. We tested the audio path locally with synthetic signals and simulated Discord sessions. We have not verified how the new effects sound on a live Discord channel.

[Setup](https://github.com/olywas/vocard/blob/v1.2.0/README.md) · [TrueNAS YAML](https://github.com/olywas/vocard/blob/v1.2.0/deploy/docker/compose.truenas.latest.yaml) · [Changes since 1.1.10](https://github.com/olywas/vocard/compare/v1.1.10...v1.2.0)

### Polski

- Bot przechowuje w pamięci do 256 profili i co minutę sprawdza ich aktywność. Po pięciu minutach bezczynności najbliższe sprzątanie zwalnia kopię profilu z RAM. Zapisane playlisty, historia i ustawienia pozostają w MongoDB.
- Karty panelu współdzielą odczyty diagnostyczne. Panel automatycznie zwalnia gotowe wyniki i przechowuje do dziesięciu oczekujących powiadomień z pierwszeństwem dla błędów.
- Pobierz raport audio, żeby porównać pamięć procesów, pamięć podręczną plików i zdarzenia związane z limitami RAM podczas odtwarzania i przerw. Nowe wpisy `AUDIO_MEMORY` pojawiają się mniej więcej co 30 sekund, gdy liczniki są dostępne. Nie trzeba zmieniać pliku Compose.
- Przy suwaku głośności w odtwarzaczu widać aktualny procent. Na większym ekranie suwak jest dłuższy i łatwiej trafić w wybraną wartość. Strzałkami zmienisz głośność o jeden punkt procentowy.
- W diagnostyce dźwięku alert o ramkach pokazuje liczniki z poprzedniej pełnej minuty. Ping głosowy Discorda ma osobną etykietę. W raporcie znajdziesz też nazwę komponentu i etap przetwarzania.
- „Polecane na dziś” i podobne utwory mają osobny limit dla każdego słuchacza. Intensywne wyszukiwanie nie zużywa tej puli. Gdy zabraknie punktów na pobranie historii lub poleceń, panel raz ponowi odczyt po czasie wskazanym przez bota. Po kolejnej odmowie nadal możesz użyć „Spróbuj ponownie”.
- Wybierz **Konsola DJ** i przeciągnij liczbę tempa lub tonacji w lewo albo w prawo. Do drobnych zmian użyj przycisków lub strzałek. Naciśnij A, B lub C, żeby zapisać pozycję. Naciśnij ponownie, żeby do niej wrócić. Punkty znikają przy zmianie utworu.
- Przytrzymaj podświetlony brzeg, żeby zatrzymać dźwięk. Obracaj płytę w przód lub w tył. Scratch wykorzystuje fragment granego utworu. W trybie Slip utwór biegnie dalej w tle. Po puszczeniu wraca płynnie w ciągu 80 ms. Przesuń środkową etykietę, żeby przewinąć utwór. Radio na żywo nie obsługuje scratchu.
- Ruchy płyty mają osobną kolejkę. Puszczenie ma pierwszeństwo przed zaległymi ruchami. Po 300 ms bez sygnału muzyka zaczyna wracać automatycznie. Czas reakcji w Discordzie zależy też od bufora głosowego i sieci.
- Gdy serwer nie obsługuje scratchu, przeglądarka odtwarza lokalny dźwięk, a po puszczeniu brzegu przewija utwór.
- Diagnostyka dźwięku rozróżnia ping bramy bota i głosu. W sekcji **Więcej pomiarów** widać rytm pracy nadajnika, oczekiwanie ramek i wolne miejsca w kolejce UDP. Godzinny raport zawiera te same pomiary.
- W sekcji **Efekty** ustaw osobno czas wejścia i wyjścia, od **Od razu** do 5 s. Domyślnie oba trwają po 1 s. Przeglądarka zapamiętuje je dla Twojego konta. Przy zamianie dwóch wykluczających się efektów obowiązuje dłuższy czas.
- Vaporwave i Nightcore stopniowo zmieniają tempo i tonację. Wyłączenie efektu przywraca ustawienia ręczne. Wybór jednego z tych efektów zastępuje drugi.
- Obrót i 8D zastępują się wzajemnie. Poprawiliśmy ustawienia karaoke, filtra dolnoprzepustowego i przesteru. Podczas pauzy zmiana efektu działa od razu.
- Gdy zmienisz efekt w trakcie przejścia, odtwarzacz kontynuuje od bieżącego miksu, jeśli nadal korzysta z tego samego toru dźwięku. Tremolo i obrót zachowują fazę. Bufor odtwarzania może opóźnić zmianę słyszaną na kanale.
- Wybierz ustawienie neutralne lub jeden z sześciu profili korektora. Na wykresie od 20 Hz do 20 kHz sprawdzisz wpływ filtra w dB. Najedź na krzywą lub wybierz suwak. Profile ściszają sąsiednie częstotliwości, więc utwór może zabrzmieć ciszej. Głośne szczyty i ręczne podbicie nadal mogą powodować przester.
- Trzy pokrętła zachowują różnice między pasmami. Powrót ze skrajnego położenia w tej samej sesji przywraca poprzedni kształt krzywej, o ile nikt nie zmienił tych pasm.
- Obracaj pokrętła korektora za krawędź lub przeciągaj od środka. Wskazówki reagują od razu. Trzy pokrętła i 15 pasm współdzielą ustawienia. W trybie edycji możesz przesuwać bloki, zmieniać ich rozmiary i przywrócić układ domyślny. Przeglądarka zapamiętuje układ osobno dla każdego konta.
- Rozwiń wykres przejścia, żeby śledzić ruch wskaźnika po dwóch krzywych. Odtwarzacz najpierw wycisza jeden utwór, potem wprowadza kolejny. Utwory nie nakładają się. Funkcja wymaga następnego utworu w kolejce. Radio na żywo nie obsługuje przejść.

**Aktualizacja** — Pobierz `ghcr.io/olywas/vocard:latest`, odtwórz kontener z tym samym katalogiem `/config` i odśwież otwarte karty. YAML pozostaje bez zmian. Bufor wysyłki nadal wynosi 600 ms. Tor audio sprawdziliśmy lokalnie na sygnałach testowych i w symulowanych sesjach Discorda. Brzmienie nowych efektów na rzeczywistym kanale Discorda nie zostało jeszcze sprawdzone.

[Instrukcja](https://github.com/olywas/vocard/blob/v1.2.0/README.md) · [Podgląd YAML-a TrueNAS](https://github.com/olywas/vocard/blob/v1.2.0/deploy/docker/compose.truenas.latest.yaml) · [Zmiany względem 1.1.10](https://github.com/olywas/vocard/compare/v1.1.10...v1.2.0)

---

## 1.1.10 · 14 grudnia 2026

### English

- Drag a full Spotify link onto the dashboard to search. Drop a track link onto the queue on the right to add it to the end. Playlist links always open a preview where you can select tracks.
- Once the bot confirms the addition or import, the dashboard clears the search it used. It keeps any new text you typed while waiting.
- The dashboard highlights the drop target. You can still drag tracks to reorder the queue.

### Polski

- Przeciągnij pełny link Spotify na panel, żeby go wyszukać. Upuść link do utworu na prawą kolejkę, żeby dodać go na końcu. Link do playlisty zawsze otwiera podgląd z wyborem utworów.
- Po potwierdzeniu dodania utworu lub importu panel czyści użyte zapytanie. Jeśli w międzyczasie wpiszesz coś nowego, wyszukiwarka zachowa nowy tekst.
- Podczas przeciągania panel podświetla cel. Zmiana kolejności utworów w kolejce nadal działa po staremu.

## 1.1.9 · 13 grudnia 2026

- Stabilny obraz `latest` korzysta z libopus 1.6.1 sprawdzonego w becie. Dotychczasowy profil dźwięku i katalog `/config` pozostają bez zmian.
- Wklej link do playlisty Spotify w wyszukiwarce i wybierz, czy dodać do kolejki całość, zaznaczone utwory lub zapisać playlistę online. Zaznaczanie działa też w zapisanej playliście.
- Formularz „Utwórz playlistę” korzysta z tego samego odczytu Spotify. Zapisane listy Spotify odświeżają się co około 24 godziny. W menu playlisty jest także „Synchronizuj teraz”. Błąd odczytu zachowuje ostatnią udaną kopię.
- Panel przyznaje każdemu użytkownikowi 500 punktów i odnawia 5 na sekundę. Wyczerpanie punktów nie przenosi użytkownika na osobną stronę. Polecenia po utworach Spotify korzystają z dopasowania w YouTube.

## 1.1.9-beta.1 · 13 grudnia 2026

- Oddzielny obraz `ghcr.io/olywas/vocard:1.1.9-beta.1` używa [libopus 1.6.1](https://opus-codec.org/downloads/) do kodowania i dekodowania. Pozostałe formaty korzystają z oryginalnej biblioteki Lavaplayer.
- Test przy budowaniu sprawdza wersję i przetwarzanie dźwięku. Raporty audio i historia ostatniej godziny rozpoznają oznaczenie bety.
- Profil dźwięku, efekty, kolejka i zapis w `/config` pozostają takie jak w 1.1.8. To próba porównawcza. Nie potwierdzono poprawy ciągłości dźwięku na rzeczywistym połączeniu Discord.

## 1.1.8 · 13 grudnia 2026

- **Awatar → Ustawienia → Diagnostyka audio** pokazuje 14 wykresów. Zakresy obejmują 1, 5, 15 i 60 minut. Po otwarciu widoku bieżące dane napływają co około sekundę. Bot przechowuje ostatnią godzinę również po zamknięciu strony.
- Można porównać opóźnienie bota i głosu, tempo odczytu ze źródła, ruch kontenera, bufor, ramki Opus, koszt kodowania i przerwy w wysyłce. W eksporcie JSONL są próbki i zdarzenia techniczne.
- Utrata uprawnień przerywa strumień. Wersja nie zmienia ustawień audio ani YAML-a. Przed wymianą kontenera pobierz raport, jeśli chcesz go zachować.

## 1.1.7 · 13 grudnia 2026

- **Awatar → Ustawienia → Diagnostyka audio**. Właściciel, administrator i osoby zarządzające serwerem mogą zobaczyć wykresy pingu i przerw w wysyłaniu UDP, rozwinąć zdarzenia i pobrać raport JSONL. Każde pobranie wymaga ponownego potwierdzenia uprawnień przez serwer aplikacji.
- Pod koniec utworu bot może przygotować początek kolejnego nagrania w pamięci. Przy pustej kolejce i włączonym autoodtwarzaniu próbuje wcześniej pobrać rekomendacje. Ręczna zmiana kolejki ma pierwszeństwo. Radio i transmisje na żywo są pomijane.
- Bez zmian w YAML-u, portach i jakości dźwięku. Raport z dotychczasowego kontenera zapisz przed aktualizacją, jeśli chcesz go zachować.

## 1.1.6 · 13 grudnia 2026

- SoundCloud dołącza do wspólnej wyszukiwarki i kolejki. Panel oznacza źródło utworu i pokazuje wyniki także wtedy, gdy jeden z serwisów odpowiada wolniej. Obsługiwane są publiczne linki oraz nagrania HLS AAC w segmentach MP4.
- Po nieudanym zatrzymaniu bot zachowuje stan odtwarzanego utworu. Raport łączy rozpoczęcie odtwarzania, polecenia i zakończenie. Wskazuje błędy źródła i podejrzenie przedwczesnego końca.
- Po błędzie źródła i zakończeniu utworu bot wyłącza powtarzanie i przechodzi do następnej pozycji bez stałego oczekiwania 10 sekund. Przy serii takich błędów kolejne próby następują w odstępach co najmniej 5 sekund.
- Aktualizacja korzysta z istniejącego YAML-a. Bufory i ustawienia jakości pozostają bez zmian.

## 1.1.5 · 13 grudnia 2026

- Efekty włączają się i wyłączają szybciej. Po zmianie filtra bot odświeża dźwięk od miejsca wskazanego przez Lavalink. Robi to tylko dla tego samego, przewijalnego nagrania. Radio i transmisje na żywo grają dalej bez przewijania.
- „Polecane na dziś” pomija radio i transmisje na żywo przy wyborze utworu. Gdy w historii są same stacje, sekcja pojawi się po odtworzeniu piosenki. Po pustym wyniku panel sprawdza do trzech utworów łącznie. „Spróbuj ponownie” sięga dalej w historię, jeśli zostały inne utwory.
- Panel rozpoznaje różne linki do tej samej piosenki, a bot obsługuje także nazwę źródła YouTube Music. Zachowano oba bufory, jakość audio i dotychczasowy Compose.

## 1.1.4 · 13 grudnia 2026

- Testowo zwiększono bufor wysyłania dźwięku z 400 do 600 ms. Krótki zastój w dostarczaniu ramek do kolejki może teraz pozostać niesłyszalny. Po kliknięciu pauzy lub zatrzymania muzykę możesz słyszeć o około 0,2 s dłużej.
- Raport UDP odróżnia grupy datagramów wysłane w krótkim czasie od opóźnień samego pomiaru. Zachowano ustawienia jakości, bufor źródła 8 s i dotychczasowy plik Compose.

## 1.1.3 · 13 grudnia 2026

- Raport dźwięku zestawia teraz w czasie UTC przerwy w wysyłaniu UDP, ograniczenia CPU, oczekiwanie na pamięć i pauzy Javy. Pomiar liczników UDP działa podczas odtwarzania i zatrzymuje się po włączeniu pauzy.
- Dane zostają w kontenerze. Raport nie zawiera nagrań, adresów ani tytułów. Instrukcję znajdziesz w sekcji [Dźwięk i krótkie przerwy](README.md#dźwięk-i-krótkie-przerwy).
- Ustawienia jakości, buforów i plik Compose pozostają bez zmian.

## 1.1.2 · 13 grudnia 2026

- Numer wersji zniknął z rogu panelu. Aby go sprawdzić, kliknij swój awatar i wybierz **Ustawienia**. Wiersz **Wersja aplikacji** znajdziesz pod wyborem koloru.
- Odtwarzanie, logowanie i konfiguracja kontenera pozostają bez zmian.

## 1.1.1 · 13 grudnia 2026

- Po chwilowej utracie połączenia z Lavalinkiem bot próbuje wznowić sesję bez ponownego rozpoczynania utworu. Gdy sesja wygasła, odtwarza stan z ostatniej znanej pozycji. Radio wraca do transmisji na żywo.
- Bot stosuje zapisaną głośność także przy starcie z panelu. Pomija powtórzone dane połączenia głosowego i spóźnione zdarzenia z poprzedniego odtworzenia.
- W lewym górnym rogu panelu widać numer uruchomionej wersji. [Raport audio](README.md#dźwięk-i-krótkie-przerwy) ułatwia porównanie przerw z poleceniami, zmianami połączenia i statystykami ramek.
- Aktualizacja nie wymaga zmian w YAML-u ani nowych portów.

## 1.1.0 · 13 grudnia 2026

- W menu między **Odkrywaj** a **Serwer** znajdziesz **Radio**. Kliknij okładkę jednej z 16 polskich stacji lub FIP, aby dodać ją do wspólnej kolejki. DJ może też od razu przełączyć odtwarzanie.
- W kolejce i historii widać nazwę stacji. Panel korzysta z istniejących uprawnień kanału głosowego. Własna lista adresów nadal zastępuje domyślne stacje.
- Bez zmian w YAML-u, katalogu danych ani wersjach silnika audio.

## 1.0.9 · 13 grudnia 2026

- Jeśli kolejka odrzuci żądanie natychmiastowego odtwarzania, bieżący utwór gra dalej. Dotyczy komendy `/forceplay` oraz panelu, gdy wszystkie wybrane utwory są duplikatami.
- Wydanie zachowuje poprawki uruchamiania panelu z 1.0.8. Obraz działa z dotychczasowym plikiem YAML i ustawieniami audio.

## 1.0.8 · 13 grudnia 2026

- Panel uruchamia się bez czekania na czcionki. Skrypty, style i czcionki interfejsu pochodzą z tego samego kontenera. Adresy skryptów i stylów zmieniają się wraz z wydaniem, aby przeglądarka nie łączyła różnych wersji panelu.
- Gdy panel nie uruchomi się w ciągu 15 sekund, można odświeżyć stronę i odczytać identyfikator błędu. Jeśli inicjalizacja zakończy się później, panel wyświetli się automatycznie.
- Aktualizacja zachowuje dotychczasowe ustawienia dźwięku, YAML i katalog danych.

## 1.0.7 · 13 grudnia 2026

- Gdy panel widzi jednego bota, pokazuje jego ikonę i nazwę bez strzałki. Najechanie kursorem lub dotknięcie nazwy już nie rozwija pustej listy ani nie przesuwa menu.
- Po utracie połączenia panel odświeża listę dostępnych botów. Aktualizacja korzysta z dotychczasowego YAML-a i katalogu danych.

## 1.0.6 · 13 grudnia 2026

- **Odkrywaj** pokazuje do 50 utworów z polskiego rankingu YouTube Music. Bot przechowuje listę przez godzinę i współdzieli ją między użytkownikami.
- **Główna** pokazuje historię odtwarzania lub informację o braku utworów. Gdy nie uda się pobrać historii, listy lub rekomendacji, panel kończy ładowanie i pozwala ponowić próbę.
- Panel pomija uszkodzone wpisy historii. Po ponownym połączeniu ignoruje spóźnione odpowiedzi z poprzedniej karty.
- Wyszukiwarka czeka na krótką przerwę w pisaniu i ogranicza powtórne zapytania. Enter działa od razu. Pobieranie rekomendacji odbywa się w tle, a okładki ładują się w miarę przewijania.
- Aktualizacja korzysta z dotychczasowego YAML-a i katalogu danych.

## 1.0.5 · 13 grudnia 2026

- Odtwarzacz może przygotować do 8 sekund nagrania z wyprzedzeniem. Kolejka wysyłki do Discorda pozostaje na 400 ms. Zwiększono jakość zmiany częstotliwości próbkowania. Złożoność kodera Opus pozostaje na poziomie 10.
- Podczas odtwarzania YouTube klienci Android z obsługą Opus mają pierwszeństwo przed klientem TV wymagającym logowania.
- Panel pokazuje właściwy czas po przewinięciu i zmianie utworu. Odświeżanie panelu na pauzie nie przesuwa już licznika.
- Logi kontenera pokazują statystyki odtwarzania i ostrzeżenia o brakujących ramkach. [Jak sprawdzić przycięcia](README.md#dźwięk-i-krótkie-przerwy).
- Dotychczasowy YAML TrueNAS i katalog danych pozostają bez zmian.

## 1.0.4 · 13 grudnia 2026

- Wyszukiwarka wraca do wyglądu z oryginalnego Vocarda. Wpisz tytuł lub wklej link. Panel automatycznie szuka w YouTube i w skonfigurowanym Spotify.
- Panel wiąże sesję ze sprawdzonym botem po odpowiedzi z Discorda. Wcześniejszy wybór bota i wyłączona pamięć przeglądarki nie blokują startu.
- Gdy bot uruchamia się później niż panel, po połączeniu ponawia identyfikację użytkownika. Panel wysyła ostatnie oczekujące wyszukiwanie po uzyskaniu połączenia.
- Bot może potwierdzić dostęp do serwera i członkostwo bezpośrednio w Discordzie, gdy brakuje danych w pamięci. Do wyszukiwania nie trzeba wchodzić na kanał głosowy.
- Przy braku odpowiedzi lub odmowie dostępu panel pokazuje kod i identyfikator pasujący do logów. Konfiguracja Compose pozostaje bez zmian.
- Ponowne logowanie korzysta z istniejącej zgody Discorda. Po ręcznym wylogowaniu panel prosi o potwierdzenie.
- Przy wyborze utworu bot sprawdza dostęp do kanału głosowego. Komunikaty rozróżniają brak kanału i brak uprawnień.
- Jeśli na serwerze są tylko komendy aplikacji, przy błędzie dostępu do serwera osoba z prawem zarządzania zobaczy przycisk instalacji bota.

## 1.0.3 · 13 grudnia 2026

- [YAML dla TrueNAS](deploy/docker/compose.truenas.latest.yaml) jawnie ustawia UID i GID `568`, zgodnie z domyślnym użytkownikiem obrazu.
- Uproszczony YAML zawiera puste pola Discorda i opcjonalne pola Spotify. Instrukcje uzupełniania pól są w [README](README.md).
- Start i kontrola gotowości akceptują istniejący plik wewnętrznych haseł w trybie `0700`, jeśli należy do użytkownika procesu. Zalecany tryb to `0600`. Pliki z uprawnieniami dla grupy lub innych użytkowników są odrzucane.

## 1.0.2 · 13 grudnia 2026

- Jeden [YAML dla TrueNAS](deploy/docker/compose.truenas.latest.yaml) udostępnia panel na adresie LAN serwera i porcie `47825`. Możesz użyć dowolnego reverse proxy z obsługą WebSocket. Podaj własny adres IP w YAML-u i w celu HTTP swojej bramki.
- Dotychczasowy YAML może pozostać bez zmian. Aktualizacja obrazu nie wymaga zmiany kluczy ani przenoszenia danych.

## 1.0.1 · 13 grudnia 2026

- Komentarze w konfiguracji TrueNAS opisują przeznaczenie pól i miejsce pobrania danych. Opcjonalne pola Spotify pozostają zakomentowane.
- Dodano [pusty wzór vocard.env](deploy/docker/vocard.env.example) oraz opis ustawień użytkownika, serwera i integracji. Dotychczasowa konfiguracja nadal działa. Nie musisz generować nowych kluczy.

## 1.0.0 · 13 grudnia 2026

Pierwsze łączne wydanie bota, panelu i instalacji TrueNAS. Wersja dotyczy forka. [Źródła i licencje](NOTICE.md).

### Panel i odtwarzanie

- Uzupełniono polskie tłumaczenia panelu i poprawiono odmianę liczby mnogiej. Polski jest domyślnym językiem WWW. Użytkownik może zmienić język w swoim profilu. Zachowano osobny wybór języka wiadomości bota, w tym polski dostępny w pierwowzorze.
- Wspólna wyszukiwarka pyta równolegle YouTube i Spotify. Można ograniczyć źródło lub wybrać YouTube Music. Panel pokazuje wyniki dostępnego źródła także przy błędzie drugiego.
- Dodano oznaczenia źródeł, miniatury, częściowe wyniki oraz ochronę przed nadpisaniem nowego zapytania starszą odpowiedzią.
- Panel przypisuje dodany utwór do konta z sesji Discorda. Osoby współdzielą kolejkę serwera. Po wznowieniu połączenia panel pobiera bieżący stan.
- Strumienie radiowe są dostępne przez pełne adresy z listy administratora. Spotify służy do wyszukiwania metadanych. Dopasowanie nagrania może dać inną wersję utworu.

### Dostęp i utrzymanie

- Jedna instalacja obsługuje jeden serwer. Panel weryfikuje członkostwo i stan OAuth. Bot sprawdza uprawnienia po stronie serwera. Dodano kontrolę pochodzenia połączeń WebSocket, wygasanie sesji i bezpieczniejsze wyświetlanie danych utworów.
- Użytkownicy mają dostęp do panelu przez nginx. Połączenie bota z panelem pozostaje wewnętrzne. Uruchomienie nie wymaga usługi aktualizacji autora pierwowzoru.
- Jedna usługa Compose, jeden obraz `latest`, jeden katalog danych. Wewnątrz działają bot, panel, nginx, MongoDB, Lavalink i moduł YouTube. Hasła wewnętrzne powstają lokalnie. Baza ma osobnego użytkownika aplikacji.
- Dodano kontrole gotowości, nadzór procesów, zamykanie po sygnale i blokadę równoczesnego użycia jednego katalogu przez dwie instancje.
- Dodano przykłady wdrożenia, testy konfiguracji, panelu i bota oraz procedurę publikacji do GitHub Container Registry.

Instalacja zaczyna się od pustego katalogu. Nie ma automatycznej migracji wolumenów z innych instalacji Vocarda.
