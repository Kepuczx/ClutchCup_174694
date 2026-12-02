# Macierz uprawnień API (testy bezpieczeństwa)

Dokument opisuje wyniki automatycznych testów autoryzacji API ClutchCup. Tabela jest generowana z tych samych danych (`PERMISSION_MATRIX` w [`tournaments/tests.py`](../tournaments/tests.py)), na których działa test `PermissionMatrixApiTests.test_permission_matrix`. Każda komórka to kod HTTP faktycznie zwrócony przez API, sprawdzony asercją.

**Wynik:** 114/114 przypadków zgodnych z oczekiwaniami (19 operacji × 6 ról).
**Uruchomienie:** `python manage.py test tournaments`: liczba testów 93, wszystkie zaliczone (2026-12-02).

## Legenda

| Symbol | Kod | Znaczenie |
|---|---|---|
| ✅ | 200 / 201 / 204 | operacja dozwolona i wykonana |
| 🔒 | 401 | brak lub nieważny token JWT |
| ⛔ | 403 | zalogowany, ale bez wymaganej roli lub własności obiektu (polski komunikat w `detail`) |
| 👻 | 404 | obiekt niewidoczny dla tej roli; API nie ujawnia, że istnieje |
| 🚫 | 405 | metoda celowo niedostępna (zmiana zgłoszeń wyłącznie przez akcje) |

## Role testowe

| Rola | Opis |
|---|---|
| Anonim | żądanie bez nagłówka `Authorization` |
| Gracz (bez drużyny) | `UserProfile.role = player`, nie jest kapitanem ani członkiem żadnej drużyny z testu |
| Kapitan drużyny | `role = player`, kapitan drużyny „Clutch Kings” z oczekującym zgłoszeniem |
| Organizator (właściciel) | `role = organizer`, `is_verified = True`, właściciel wszystkich turniejów z testu |
| Inny organizator | `role = organizer`, nie jest właścicielem żadnego turnieju z testu |
| Admin (is_staff, bez profilu) | `createsuperuser` bez `UserProfile`; widzi wszystkie obiekty, moderuje turnieje (`IsTournamentOwner`), ale nie działa w imieniu kapitana ani w roli gracza/organizatora |

## Wyniki

| # | Operacja | Obiekt | Metoda i ścieżka | Anonim | Gracz (bez drużyny) | Kapitan drużyny | Organizator (właściciel) | Inny organizator | Admin (is_staff, bez profilu) |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Lista turniejów | – | `GET /tournaments/api/v1/tournaments/` | ✅ 200 | ✅ 200 | ✅ 200 | ✅ 200 | ✅ 200 | ✅ 200 |
| 2 | Szczegóły nieopublikowanego szkicu | nieopublikowany szkic organizatora | `GET /tournaments/api/v1/tournaments/{id}/` | 👻 404 | 👻 404 | 👻 404 | ✅ 200 | 👻 404 | ✅ 200 |
| 3 | Utworzenie turnieju | – | `POST /tournaments/api/v1/tournaments/` | 🔒 401 | ⛔ 403 | ⛔ 403 | ✅ 201 | ✅ 201 | ⛔ 403 |
| 4 | Edycja turnieju | otwarty turniej organizatora | `PATCH /tournaments/api/v1/tournaments/{id}/` | 🔒 401 | ⛔ 403 | ⛔ 403 | ✅ 200 | ⛔ 403 | ✅ 200 |
| 5 | Usunięcie turnieju (szkic) | opublikowany szkic (zapowiedź) | `DELETE /tournaments/api/v1/tournaments/{id}/` | 🔒 401 | ⛔ 403 | ⛔ 403 | ✅ 204 | ⛔ 403 | ✅ 204 |
| 6 | Otwarcie zapisów | opublikowany szkic (zapowiedź) | `POST /tournaments/api/v1/tournaments/{id}/open-registration/` | 🔒 401 | ⛔ 403 | ⛔ 403 | ✅ 200 | ⛔ 403 | ✅ 200 |
| 7 | Start turnieju | turniej gotowy do startu | `POST /tournaments/api/v1/tournaments/{id}/start/` | 🔒 401 | ⛔ 403 | ⛔ 403 | ✅ 200 | ⛔ 403 | ✅ 200 |
| 8 | Zgłoszenie drużyny do turnieju | drugi otwarty turniej | `POST /tournaments/api/v1/tournaments/{id}/register/` | 🔒 401 | ⛔ 403 | ✅ 201 | ⛔ 403 | ⛔ 403 | ⛔ 403 |
| 9 | Lista zgłoszeń | – | `GET /tournaments/api/v1/registrations/` | 🔒 401 | ✅ 200 | ✅ 200 | ✅ 200 | ✅ 200 | ✅ 200 |
| 10 | Potwierdzenie zgłoszenia | oczekujące zgłoszenie drużyny kapitana | `POST /tournaments/api/v1/registrations/{id}/confirm/` | 🔒 401 | 👻 404 | ⛔ 403 | ✅ 200 | 👻 404 | ✅ 200 |
| 11 | Anulowanie zgłoszenia drużyny kapitana | oczekujące zgłoszenie drużyny kapitana | `POST /tournaments/api/v1/registrations/{id}/cancel/` | 🔒 401 | 👻 404 | ✅ 200 | ✅ 200 | 👻 404 | ⛔ 403 |
| 12 | Anulowanie cudzego potwierdzonego zgłoszenia | potwierdzone zgłoszenie innej drużyny | `POST /tournaments/api/v1/registrations/{id}/cancel/` | 🔒 401 | ⛔ 403 | ⛔ 403 | ✅ 200 | ⛔ 403 | ⛔ 403 |
| 13 | Usunięcie zgłoszenia (DELETE) | oczekujące zgłoszenie drużyny kapitana | `DELETE /tournaments/api/v1/registrations/{id}/` | 🔒 401 | 🚫 405 | 🚫 405 | 🚫 405 | 🚫 405 | 🚫 405 |
| 14 | Raport wyniku meczu | zaplanowany mecz trwającego turnieju | `POST /tournaments/api/v1/matches/{id}/report-score/` | 🔒 401 | ⛔ 403 | ⛔ 403 | ✅ 200 | ⛔ 403 | ✅ 200 |
| 15 | Utworzenie drużyny | – | `POST /tournaments/api/v1/teams/` | 🔒 401 | ✅ 201 | ✅ 201 | ⛔ 403 | ⛔ 403 | ⛔ 403 |
| 16 | Edycja drużyny | drużyna kapitana | `PATCH /tournaments/api/v1/teams/{id}/` | 🔒 401 | ⛔ 403 | ✅ 200 | ⛔ 403 | ⛔ 403 | ⛔ 403 |
| 17 | Usunięcie drużyny | druga drużyna kapitana (bez historii) | `DELETE /tournaments/api/v1/teams/{id}/` | 🔒 401 | ⛔ 403 | ✅ 204 | ⛔ 403 | ⛔ 403 | ⛔ 403 |
| 18 | Dodanie gry | – | `POST /tournaments/api/v1/games/` | 🔒 401 | ⛔ 403 | ⛔ 403 | ⛔ 403 | ⛔ 403 | ✅ 201 |
| 19 | Profil /me/ | – | `GET /tournaments/api/me/` | 🔒 401 | ✅ 200 | ✅ 200 | ✅ 200 | ✅ 200 | 👻 404 |

## Izolacja przypadków

Każde z 114 wywołań działa we własnej transakcji wycofywanej po odczytaniu kodu. Przypadki nie wpływają więc na siebie: na przykład usunięcie turnieju przez organizatora nie zmienia wyniku tej samej operacji dla admina. Osobny test (`test_forbidden_actions_leave_database_unchanged`) potwierdza, że odrzucone żądania (403) nie zmieniają stanu bazy.

Czułość macierzy sprawdzono, celowo psując jedno oczekiwanie (organizator, edycja turnieju: 200 → 403). Test zakończył się wtedy błędem `AssertionError: 200 != 403` z dokładnym wskazaniem komórki.

## Klasy uprawnień

| Klasa | Gdzie użyta |
|---|---|
| `IsAdminOrReadOnly` | `games/`, `tags/` (zapis tylko `is_staff`) |
| `IsOrganizerOrReadOnly` | `POST tournaments/` |
| `IsTournamentOwner` | edycja, usunięcie, `open-registration`, `start`, `registrations/{id}/confirm/`, `matches/{id}/report-score/` (właściciel lub `is_staff`) |
| `IsPlayer` | `POST teams/` |
| `IsTeamCaptain` | edycja i usunięcie drużyny |
| `IsRegistrationParty` | `registrations/{id}/cancel/` (kapitan zgłoszonej drużyny lub organizator turnieju) |

Kapitana zgłaszanej drużyny w `POST tournaments/{id}/register/` sprawdza akcja (wiersz 4 tabeli D.6 w [`.spec/02_api_contracts.md`](../.spec/02_api_contracts.md)), bo drużyna jest wskazywana w treści żądania, a nie w URL.

## Uwierzytelnianie JWT (`JwtAuthApiTests`)

| Scenariusz | Oczekiwany wynik |
|---|---|
| `POST /api/token/` z poprawnymi danymi | 200; `access`, `refresh`, `user`; claims `username`, `email`, `role` |
| `POST /api/token/` z błędnym hasłem lub loginem | 401 |
| `POST /api/token/refresh/` z ważnym / zepsutym tokenem | 200 / 401 |
| `POST /api/token/verify/` z ważnym / zepsutym tokenem | 200 / 401 |
| `GET /tournaments/api/me/` bez tokenu / z zepsutym / z ważnym | 401 / 401 / 200 |
| `PATCH /tournaments/api/me/` z próbą zmiany `role` | 200, rola bez zmian |
| `PUT /tournaments/api/me/` | 405 |
| `POST /tournaments/api/change-password/`: złe stare hasło / poprawne | 400 / 200; logowanie starym hasłem 401, nowym 200 |
| `POST /tournaments/api/register/`, potem logowanie | 201; token z `role = organizer` |
| Superuser bez profilu | token z `role = null`; `GET /me/` daje 404 |
