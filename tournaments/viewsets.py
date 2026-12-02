import logging

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q, ProtectedError, Sum
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated, IsAuthenticatedOrReadOnly
from rest_framework.response import Response

from .exceptions import ConflictError
from .filters import GameFilter, MatchFilter, RegistrationFilter, TeamFilter, TournamentFilter
from .models import (
    CANCELLATION_CUTOFF,
    MAX_SUBSTITUTES,
    MIN_TEAMS_TO_START,
    Game,
    Match,
    Tag,
    Team,
    Tournament,
    TournamentRegistration,
)
from .openapi import (
    NOT_FOUND,
    TOURNAMENT_OWNER_ONLY,
    UNAUTHORIZED,
    conflict,
    detail_response,
    validation_response,
)
from .permissions import (
    IsAdminOrReadOnly,
    IsOrganizerOrReadOnly,
    IsPlayer,
    IsRegistrationParty,
    IsTeamCaptain,
    IsTournamentOwner,
)
from .serializers import (
    GameSerializer,
    MatchReportResultSerializer,
    MatchScoreSerializer,
    MatchSerializer,
    RegistrationCancelSerializer,
    StandingSerializer,
    TagSerializer,
    TeamListSerializer,
    TeamModelSerializer,
    TournamentListSerializer,
    TournamentModelSerializer,
    TournamentRegistrationCreateSerializer,
    TournamentRegistrationCreatedSerializer,
    TournamentRegistrationSerializer,
    TournamentStartResultSerializer,
)

logger = logging.getLogger(__name__)
User = get_user_model()

Status = Tournament.Status
RegStatus = TournamentRegistration.Status
ACTIVE = TournamentRegistration.ACTIVE_STATUSES

MSG_DUPLICATE_REGISTRATION = 'Ta drużyna jest już zgłoszona do tego turnieju.'
OPEN_STATE_LOCKED_FIELDS = {'game': 'game_id', 'format': 'format', 'entry_fee': 'entry_fee'}


def visible_tournaments_q(user, prefix=''):
    if user.is_staff:
        return Q()
    published = Q(**{f'{prefix}is_published': True})
    if user.is_authenticated:
        return published | Q(**{f'{prefix}organizer': user})
    return published


def lock_tournament(pk):
    return Tournament.objects.select_for_update().select_related('game', 'organizer').get(pk=pk)


def wrong_status(tournament):
    return ConflictError(
        f'Operacja niedozwolona dla turnieju w statusie „{tournament.get_status_display()}”.'
    )


def ensure_team_eligible(tournament, team):
    team_size = tournament.game.team_size
    members_count = team.members.count()
    if not team_size <= members_count <= team_size + MAX_SUBSTITUTES:
        raise ValidationError({'team': [
            f'Drużyna musi liczyć od {team_size} do {team_size + MAX_SUBSTITUTES} zawodników '
            f'(gra {tournament.game.name} wymaga składu {team_size}-osobowego), '
            f'a liczy {members_count}.'
        ]})
    if team.members.filter(pk=tournament.organizer_id).exists():
        raise ValidationError({'team': [
            'Organizator turnieju nie może występować w zgłaszanej drużynie.'
        ]})
    other_registrations = TournamentRegistration.objects.filter(
        tournament=tournament, status__in=ACTIVE
    ).exclude(team=team)
    clashing = (
        User.objects.filter(
            pk__in=team.members.values('pk'),
            teams__registrations__in=other_registrations,
        )
        .select_related('profile')
        .distinct()
        .order_by('username')
    )
    if clashing:
        names = ', '.join(
            getattr(getattr(user, 'profile', None), 'nickname', user.username)
            for user in clashing
        )
        raise ConflictError(
            f'Zawodnicy {names} są już zgłoszeni do tego turnieju w innej drużynie.'
        )


def single_elimination_pairs(teams):
    return [(teams[i], teams[i + 1]) for i in range(0, len(teams) - 1, 2)]


def single_elimination_first_round(seeds):
    bracket_size = 1
    while bracket_size < len(seeds):
        bracket_size *= 2
    byes = bracket_size - len(seeds)
    playing = seeds[byes:]
    pairs = [(playing[i], playing[-1 - i]) for i in range(len(playing) // 2)]
    return pairs, seeds[:byes]


def round_robin_schedule(seeds):
    slots = list(seeds)
    if len(slots) % 2:
        slots.append(None)
    size = len(slots)
    rounds = []
    for _ in range(size - 1):
        rounds.append([
            (slots[i], slots[size - 1 - i])
            for i in range(size // 2)
            if slots[i] is not None and slots[size - 1 - i] is not None
        ])
        slots = [slots[0], slots[-1], *slots[1:-1]]
    return rounds


def confirmed_seeds(tournament):
    return [
        registration.team
        for registration in tournament.registrations.filter(status=RegStatus.CONFIRMED)
        .select_related('team')
        .order_by('registered_at', 'id')
    ]


class ActionPermissionsMixin:
    action_permissions = {}

    def get_permissions(self):
        classes = self.action_permissions.get(self.action, self.permission_classes)
        return [permission() for permission in classes]


@extend_schema(tags=['Gry'])
class GameViewSet(viewsets.ModelViewSet):
    permission_classes = (IsAdminOrReadOnly,)
    queryset = Game.objects.annotate(tournaments_count=Count('tournaments', distinct=True))
    serializer_class = GameSerializer
    filterset_class = GameFilter
    search_fields = ('name',)
    ordering_fields = ('name', 'team_size', 'tournaments_count')

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError:
            raise ConflictError('Nie można usunąć gry, do której przypisano turnieje.')


@extend_schema(tags=['Tagi'])
class TagViewSet(viewsets.ModelViewSet):
    permission_classes = (IsAdminOrReadOnly,)
    queryset = Tag.objects.all()
    serializer_class = TagSerializer
    search_fields = ('name',)
    ordering_fields = ('name',)


@extend_schema(tags=['Drużyny'])
class TeamViewSet(ActionPermissionsMixin, viewsets.ModelViewSet):
    permission_classes = (IsAuthenticatedOrReadOnly,)
    action_permissions = {
        'create': (IsAuthenticated, IsPlayer),
        'update': (IsAuthenticated, IsTeamCaptain),
        'partial_update': (IsAuthenticated, IsTeamCaptain),
        'destroy': (IsAuthenticated, IsTeamCaptain),
    }
    queryset = (
        Team.objects.select_related('captain__profile')
        .prefetch_related('members__profile')
        .annotate(members_count=Count('members', distinct=True))
    )
    filterset_class = TeamFilter
    search_fields = ('name', 'tag')
    ordering_fields = ('name', 'created_at', 'members_count')

    def get_serializer_class(self):
        if self.action == 'list':
            return TeamListSerializer
        return TeamModelSerializer

    def perform_create(self, serializer):
        serializer.save(captain=self.request.user)

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError:
            raise ConflictError('Nie można usunąć drużyny, która uczestniczyła w turniejach.')


@extend_schema(tags=['Turnieje'])
class TournamentViewSet(ActionPermissionsMixin, viewsets.ModelViewSet):
    permission_classes = (IsAuthenticatedOrReadOnly,)
    action_permissions = {
        'create': (IsAuthenticated, IsOrganizerOrReadOnly),
        'update': (IsAuthenticated, IsTournamentOwner),
        'partial_update': (IsAuthenticated, IsTournamentOwner),
        'destroy': (IsAuthenticated, IsTournamentOwner),
        'open_registration': (IsAuthenticated, IsTournamentOwner),
        'start': (IsAuthenticated, IsTournamentOwner),
        'register': (IsAuthenticated,),
    }
    filterset_class = TournamentFilter
    search_fields = ('title', 'description', 'game__name')
    ordering_fields = ('start_date', 'registration_deadline', 'prize_pool', 'entry_fee', 'created_at')
    ordering = ('start_date', 'id')

    def get_queryset(self):
        return (
            Tournament.objects.select_related('game', 'organizer')
            .prefetch_related('tags')
            .annotate(active_registrations_count=Count(
                'registrations',
                filter=Q(registrations__status__in=ACTIVE),
                distinct=True,
            ))
            .filter(visible_tournaments_q(self.request.user))
        )

    def get_serializer_class(self):
        if self.action in ('list', 'upcoming'):
            return TournamentListSerializer
        if self.action == 'register':
            return TournamentRegistrationCreateSerializer
        if self.action == 'registrations':
            return TournamentRegistrationSerializer
        return TournamentModelSerializer

    def perform_create(self, serializer):
        serializer.save(organizer=self.request.user, status=Status.DRAFT)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        with transaction.atomic():
            tournament = lock_tournament(instance.pk)
            serializer = self.get_serializer(tournament, data=request.data, partial=partial)
            self._ensure_status_allows_edit(tournament, serializer)
            serializer.is_valid(raise_exception=True)
            if tournament.status == Status.OPEN:
                self._ensure_open_state_edit(tournament, serializer.validated_data)
            serializer.save()
        return Response(serializer.data)

    def _ensure_status_allows_edit(self, tournament, serializer):
        if tournament.status in (Status.DRAFT, Status.OPEN):
            return
        writable = {name for name, field in serializer.fields.items() if not field.read_only}
        changed = writable & set(self.request.data)
        if tournament.status == Status.FINISHED and changed <= {'is_published'}:
            return
        raise ConflictError(
            f'Turnieju w statusie „{tournament.get_status_display()}” nie można edytować.'
        )

    def _ensure_open_state_edit(self, tournament, data):
        locked = [
            api_name for field, api_name in OPEN_STATE_LOCKED_FIELDS.items()
            if field in data and data[field] != getattr(tournament, field)
        ]
        if locked:
            raise ConflictError(
                f'Pola {", ".join(locked)} nie mogą być zmieniane po otwarciu zapisów.'
            )
        if 'prize_pool' in data and data['prize_pool'] < tournament.prize_pool:
            raise ConflictError('Pulę nagród można jedynie zwiększyć po otwarciu zapisów.')
        for field in ('registration_deadline', 'start_date'):
            if field in data and data[field] < getattr(tournament, field):
                raise ConflictError('Po otwarciu zapisów terminy można jedynie przesuwać na później.')

    def perform_destroy(self, instance):
        if instance.status != Status.DRAFT:
            raise ConflictError('Można usunąć wyłącznie turniej w statusie szkicu.')
        instance.delete()

    @extend_schema(
        summary='Nadchodzące turnieje',
        description=(
            'Opublikowane turnieje, które jeszcze się nie rozpoczęły: zapowiedzi (`draft`) '
            'i turnieje z otwartymi zapisami (`open`), posortowane po dacie rozpoczęcia. '
            'Obsługuje te same filtry, wyszukiwanie i paginację (`page`, `page_size`) co lista.'
        ),
        responses={200: TournamentListSerializer(many=True)},
    )
    @action(detail=False, methods=['get'])
    def upcoming(self, request):
        queryset = self.filter_queryset(self.get_queryset()).filter(
            is_published=True,
            status__in=(Status.DRAFT, Status.OPEN),
            start_date__gt=timezone.now(),
        ).order_by('start_date', 'id')
        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        summary='Otwarcie zapisów',
        description=(
            'Przejście `draft → open` z automatyczną publikacją turnieju (INV-08). '
            'Wymaga zweryfikowanego organizatora i terminu zapisów w przyszłości.'
        ),
        request=None,
        responses={
            200: TournamentModelSerializer,
            401: UNAUTHORIZED,
            403: TOURNAMENT_OWNER_ONLY,
            404: NOT_FOUND,
            409: conflict(
                'zły status, miniony termin zapisów lub niezweryfikowany organizator.',
                'Operacja niedozwolona dla turnieju w statusie „Zapisy otwarte”.',
                'Nie można otworzyć zapisów – termin zapisów już minął.',
                'Tylko zweryfikowany organizator może otworzyć zapisy.',
            ),
        },
    )
    @action(detail=True, methods=['post'], url_path='open-registration')
    def open_registration(self, request, pk=None):
        instance = self.get_object()
        with transaction.atomic():
            tournament = lock_tournament(instance.pk)
            if tournament.status != Status.DRAFT:
                raise wrong_status(tournament)
            if tournament.registration_deadline <= timezone.now():
                raise ConflictError('Nie można otworzyć zapisów – termin zapisów już minął.')
            profile = getattr(tournament.organizer, 'profile', None)
            if not (profile and profile.is_verified):
                raise ConflictError('Tylko zweryfikowany organizator może otworzyć zapisy.')
            tournament.status = Status.OPEN
            tournament.is_published = True
            tournament.save(update_fields=['status', 'is_published'])
        return Response(TournamentModelSerializer(tournament).data)

    @extend_schema(
        summary='Zgłoszenie drużyny do turnieju',
        description=(
            'Kapitan zgłasza swoją drużynę. Operacja działa w `transaction.atomic()` z blokadą '
            '`select_for_update()` na turnieju, więc limit `max_teams` nie może zostać '
            'przekroczony nawet przy równoległych żądaniach (INV-01). Sprawdzenia: okno zapisów '
            '(INV-02), rozmiar składu względem `game.team_size` (INV-03), unikalność zawodników '
            '(INV-04), brak ponownej rejestracji (INV-07) i konflikt interesów (INV-12). '
            'Nowe zgłoszenie ma status `pending`.'
        ),
        request=TournamentRegistrationCreateSerializer,
        responses={
            201: TournamentRegistrationCreatedSerializer,
            400: validation_response(
                'Nieistniejąca drużyna, zły rozmiar składu lub organizator w składzie.',
                ('Zły rozmiar składu', {'team': [
                    'Drużyna musi liczyć od 5 do 7 zawodników (gra Counter-Strike 2 wymaga '
                    'składu 5-osobowego), a liczy 4.'
                ]}),
            ),
            401: UNAUTHORIZED,
            403: detail_response(
                'Zgłaszający nie jest kapitanem wskazanej drużyny.',
                ('Nie kapitan', 'Tylko kapitan drużyny może zgłosić ją do turnieju.'),
            ),
            404: NOT_FOUND,
            409: conflict(
                'zapisy zamknięte, duplikat, kolizja zawodników lub brak miejsc.',
                'Zapisy do tego turnieju nie są otwarte.',
                'Termin zapisów do tego turnieju minął.',
                'Ta drużyna jest już zgłoszona do tego turnieju.',
                'Brak wolnych miejsc – turniej osiągnął limit 16 drużyn.',
            ),
        },
    )
    @action(detail=True, methods=['post'])
    def register(self, request, pk=None):
        instance = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        team = serializer.validated_data['team']
        if team.captain_id != request.user.pk:
            raise PermissionDenied('Tylko kapitan drużyny może zgłosić ją do turnieju.')
        try:
            with transaction.atomic():
                registration, slots_left = self._register_team(instance.pk, team)
        except IntegrityError:
            raise ConflictError(MSG_DUPLICATE_REGISTRATION)
        serializer = TournamentRegistrationCreatedSerializer(
            registration, context={'slots_left': slots_left}
        )
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def _register_team(self, tournament_pk, team):
        tournament = lock_tournament(tournament_pk)
        now = timezone.now()
        if tournament.status != Status.OPEN:
            raise ConflictError('Zapisy do tego turnieju nie są otwarte.')
        if now >= tournament.registration_deadline:
            raise ConflictError('Termin zapisów do tego turnieju minął.')
        existing = tournament.registrations.filter(team=team).first()
        if existing and existing.status in ACTIVE:
            raise ConflictError(MSG_DUPLICATE_REGISTRATION)
        if existing:
            raise ConflictError(
                'Zgłoszenie tej drużyny zostało anulowane – ponowna rejestracja '
                'do tego turnieju nie jest możliwa.'
            )
        ensure_team_eligible(tournament, team)
        active = tournament.registrations.filter(status__in=ACTIVE).count()
        if active >= tournament.max_teams:
            raise ConflictError(
                f'Brak wolnych miejsc – turniej osiągnął limit {tournament.max_teams} drużyn.'
            )
        registration = TournamentRegistration.objects.create(
            tournament=tournament, team=team, status=RegStatus.PENDING
        )
        return registration, tournament.max_teams - active - 1

    @extend_schema(
        summary='Start turnieju',
        description=(
            'Przejście `open → ongoing` (INV-09): anuluje zgłoszenia `pending` i generuje mecze. '
            'W formacie `single_elimination` tworzy 1. rundę drabinki z wolnymi losami, '
            'a w `round_robin` cały terminarz algorytmem kołowym. Wymaga zakończonych zapisów '
            'lub kompletu potwierdzonych drużyn oraz co najmniej 2 potwierdzonych drużyn.'
        ),
        request=None,
        responses={
            200: TournamentStartResultSerializer,
            401: UNAUTHORIZED,
            403: TOURNAMENT_OWNER_ONLY,
            404: NOT_FOUND,
            409: conflict(
                'zły status, trwające zapisy lub za mało potwierdzonych drużyn.',
                'Turniej można rozpocząć po zakończeniu zapisów lub po zapełnieniu wszystkich '
                'miejsc potwierdzonymi drużynami.',
                'Do rozpoczęcia turnieju potrzebne są co najmniej 2 potwierdzone drużyny.',
            ),
        },
    )
    @action(detail=True, methods=['post'])
    def start(self, request, pk=None):
        instance = self.get_object()
        with transaction.atomic():
            tournament = lock_tournament(instance.pk)
            if tournament.status != Status.OPEN:
                raise wrong_status(tournament)
            confirmed_count = tournament.registrations.filter(status=RegStatus.CONFIRMED).count()
            registration_closed = timezone.now() >= tournament.registration_deadline
            if not (registration_closed or confirmed_count == tournament.max_teams):
                raise ConflictError(
                    'Turniej można rozpocząć po zakończeniu zapisów lub po zapełnieniu '
                    'wszystkich miejsc potwierdzonymi drużynami.'
                )
            if confirmed_count < MIN_TEAMS_TO_START:
                raise ConflictError(
                    f'Do rozpoczęcia turnieju potrzebne są co najmniej '
                    f'{MIN_TEAMS_TO_START} potwierdzone drużyny.'
                )
            cancelled_pending = tournament.registrations.filter(
                status=RegStatus.PENDING
            ).update(status=RegStatus.CANCELLED, updated_at=timezone.now())
            seeds = confirmed_seeds(tournament)
            if tournament.format == Tournament.Format.SINGLE_ELIMINATION:
                pairs, byes = single_elimination_first_round(seeds)
                matches = [
                    Match(tournament=tournament, round_number=1, team_a=a, team_b=b)
                    for a, b in pairs
                ]
            else:
                byes = []
                matches = [
                    Match(tournament=tournament, round_number=number, team_a=a, team_b=b)
                    for number, pairs in enumerate(round_robin_schedule(seeds), start=1)
                    for a, b in pairs
                ]
            Match.objects.bulk_create(matches)
            tournament.status = Status.ONGOING
            tournament.save(update_fields=['status'])
        return Response(TournamentStartResultSerializer({
            'detail': 'Turniej został rozpoczęty.',
            'status': tournament.status,
            'cancelled_pending': cancelled_pending,
            'matches_created': len(matches),
            'byes': [team.tag for team in byes],
        }).data)

    @extend_schema(
        summary='Zgłoszenia do turnieju',
        description=(
            'Organizator turnieju widzi wszystkie zgłoszenia, pozostali użytkownicy tylko '
            'potwierdzone (`confirmed`). Lista jest paginowana.'
        ),
        responses={200: TournamentRegistrationSerializer(many=True), 404: NOT_FOUND},
    )
    @action(detail=True, methods=['get'])
    def registrations(self, request, pk=None):
        tournament = self.get_object()
        queryset = tournament.registrations.select_related('tournament', 'team')
        if tournament.organizer_id != request.user.pk:
            queryset = queryset.filter(status=RegStatus.CONFIRMED)
        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)

    @extend_schema(
        summary='Tabela wyników turnieju',
        description=(
            'Tabela liczona agregacją `Count`/`Sum` po rozegranych meczach. Punktacja: '
            'wygrana 3, remis 1, porażka 0. Sortowanie: punkty, bilans, skrót drużyny. '
            'Turniej bez meczów zwraca pustą listę. Lista nie jest paginowana.'
        ),
        responses={200: StandingSerializer(many=True), 404: NOT_FOUND},
    )
    @action(detail=True, methods=['get'], pagination_class=None)
    def standings(self, request, pk=None):
        tournament = self.get_object()
        if not tournament.matches.exists():
            return Response([])
        table = {
            team.pk: {
                'team_id': team.pk, 'tag': team.tag, 'played': 0, 'wins': 0, 'draws': 0,
                'losses': 0, 'points': 0, 'score_for': 0, 'score_against': 0,
            }
            for team in confirmed_seeds(tournament)
        }
        completed = tournament.matches.filter(status=Match.Status.COMPLETED)
        for side, opponent in (('team_a', 'team_b'), ('team_b', 'team_a')):
            rows = completed.values(side).annotate(
                played=Count('id'),
                wins=Count('id', filter=Q(winner=F(side))),
                draws=Count('id', filter=Q(winner__isnull=True)),
                score_for=Sum(f'score_{side[-1]}'),
                score_against=Sum(f'score_{opponent[-1]}'),
            )
            for row in rows:
                entry = table.get(row[side])
                if entry is None:
                    continue
                for key in ('played', 'wins', 'draws', 'score_for', 'score_against'):
                    entry[key] += row[key]
        for entry in table.values():
            entry['losses'] = entry['played'] - entry['wins'] - entry['draws']
            entry['points'] = 3 * entry['wins'] + entry['draws']
        ranking = sorted(
            table.values(),
            key=lambda e: (-e['points'], -(e['score_for'] - e['score_against']), e['tag']),
        )
        return Response(StandingSerializer(ranking, many=True).data)


@extend_schema(tags=['Zgłoszenia'])
class TournamentRegistrationViewSet(
    ActionPermissionsMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = (IsAuthenticated,)
    action_permissions = {
        'confirm': (IsAuthenticated, IsTournamentOwner),
        'cancel': (IsAuthenticated, IsRegistrationParty),
    }
    filterset_class = RegistrationFilter
    ordering_fields = ('registered_at', 'updated_at')

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return TournamentRegistration.objects.none()
        user = self.request.user
        queryset = TournamentRegistration.objects.select_related(
            'tournament__game', 'team__captain'
        )
        if user.is_staff:
            return queryset
        return (
            queryset
            .filter(
                Q(team__captain=user)
                | Q(team__members=user)
                | Q(tournament__organizer=user)
                | Q(status=RegStatus.CONFIRMED, tournament__is_published=True)
            )
            .distinct()
        )

    def get_serializer_class(self):
        if self.action == 'cancel':
            return RegistrationCancelSerializer
        return TournamentRegistrationSerializer

    @extend_schema(
        summary='Potwierdzenie zgłoszenia',
        description=(
            'Przejście `pending → confirmed` w transakcji z blokadą turnieju. Skład drużyny '
            'jest walidowany ponownie (INV-03, INV-04, INV-12), bo mógł się zmienić od zgłoszenia.'
        ),
        request=None,
        responses={
            200: TournamentRegistrationSerializer,
            400: validation_response(
                'Skład drużyny nie spełnia już wymagań turnieju.',
                ('Za mały skład', {'team': [
                    'Drużyna musi liczyć od 5 do 7 zawodników (gra Counter-Strike 2 wymaga '
                    'składu 5-osobowego), a liczy 3.'
                ]}),
            ),
            401: UNAUTHORIZED,
            403: TOURNAMENT_OWNER_ONLY,
            404: NOT_FOUND,
            409: conflict(
                'turniej nie przyjmuje zgłoszeń, zgłoszenie nie oczekuje lub kolizja zawodników.',
                'Zgłoszenia można potwierdzać tylko w trakcie zapisów.',
                'Można potwierdzić tylko oczekujące zgłoszenie.',
            ),
        },
    )
    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        instance = self.get_object()
        with transaction.atomic():
            tournament = lock_tournament(instance.tournament_id)
            registration = (
                TournamentRegistration.objects.select_for_update()
                .select_related('team')
                .get(pk=instance.pk)
            )
            if tournament.status != Status.OPEN:
                raise ConflictError('Zgłoszenia można potwierdzać tylko w trakcie zapisów.')
            if registration.status != RegStatus.PENDING:
                raise ConflictError('Można potwierdzić tylko oczekujące zgłoszenie.')
            ensure_team_eligible(tournament, registration.team)
            registration.status = RegStatus.CONFIRMED
            registration.save(update_fields=['status', 'updated_at'])
        registration.tournament = tournament
        return Response(TournamentRegistrationSerializer(registration).data)

    @extend_schema(
        summary='Anulowanie zgłoszenia',
        description=(
            'Reguły czasowe INV-06: kapitan anuluje zgłoszenie `pending` do startu turnieju, '
            'a `confirmed` najpóźniej 24 godziny przed `start_date`. Organizator może anulować '
            'każde aktywne zgłoszenie do startu turnieju. Anulowanie jest ostateczne (INV-07). '
            'Zwykłe `DELETE` na zgłoszeniu zwraca 405.'
        ),
        request=RegistrationCancelSerializer,
        responses={
            200: TournamentRegistrationSerializer,
            400: validation_response('Zbyt długie uzasadnienie (`reason`, maks. 200 znaków).'),
            401: UNAUTHORIZED,
            403: detail_response(
                'Użytkownik nie jest kapitanem zgłoszonej drużyny ani organizatorem turnieju.',
                ('Obca strona', 'Tylko kapitan zgłoszonej drużyny lub organizator turnieju '
                                'może anulować to zgłoszenie.'),
            ),
            404: NOT_FOUND,
            409: conflict(
                'zgłoszenie już anulowane, turniej rozpoczęty lub minął termin 24 h.',
                'To zgłoszenie zostało już anulowane.',
                'Nie można anulować zgłoszenia po rozpoczęciu turnieju.',
                'Potwierdzone zgłoszenie można anulować najpóźniej 24 godziny przed '
                'rozpoczęciem turnieju. Skontaktuj się z organizatorem.',
            ),
        },
    )
    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        instance = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        is_organizer = instance.tournament.organizer_id == request.user.pk
        with transaction.atomic():
            tournament = lock_tournament(instance.tournament_id)
            registration = (
                TournamentRegistration.objects.select_for_update()
                .select_related('team')
                .get(pk=instance.pk)
            )
            if registration.status == RegStatus.CANCELLED:
                raise ConflictError('To zgłoszenie zostało już anulowane.')
            if tournament.status != Status.OPEN:
                raise ConflictError('Nie można anulować zgłoszenia po rozpoczęciu turnieju.')
            cutoff = tournament.start_date - CANCELLATION_CUTOFF
            if (
                not is_organizer
                and registration.status == RegStatus.CONFIRMED
                and timezone.now() >= cutoff
            ):
                raise ConflictError(
                    'Potwierdzone zgłoszenie można anulować najpóźniej 24 godziny przed '
                    'rozpoczęciem turnieju. Skontaktuj się z organizatorem.'
                )
            registration.status = RegStatus.CANCELLED
            registration.save(update_fields=['status', 'updated_at'])
        logger.info(
            'Zgłoszenie %s anulowane przez %s. Powód: %s',
            registration.pk, request.user.username, serializer.validated_data.get('reason', ''),
        )
        registration.tournament = tournament
        return Response(TournamentRegistrationSerializer(registration).data)


@extend_schema(tags=['Mecze'])
class MatchViewSet(ActionPermissionsMixin, viewsets.ReadOnlyModelViewSet):
    permission_classes = (IsAuthenticatedOrReadOnly,)
    action_permissions = {'report_score': (IsAuthenticated, IsTournamentOwner)}
    filterset_class = MatchFilter
    ordering_fields = ('round_number', 'completed_at')

    def get_queryset(self):
        return Match.objects.select_related('tournament', 'team_a', 'team_b', 'winner').filter(
            visible_tournaments_q(self.request.user, prefix='tournament__')
        )

    def get_serializer_class(self):
        if self.action == 'report_score':
            return MatchScoreSerializer
        return MatchSerializer

    @extend_schema(
        summary='Raport wyniku meczu',
        description=(
            'Zapisuje wynik i zwycięzcę (INV-11). W `single_elimination` remis jest niedozwolony, '
            'a po zakończeniu rundy system sam tworzy kolejną rundę. Po ostatnim meczu turniej '
            'przechodzi w status `finished`. Wynik jest niezmienny.'
        ),
        request=MatchScoreSerializer,
        responses={
            200: MatchReportResultSerializer,
            400: validation_response(
                'Wynik ujemny lub remis w formacie pucharowym.',
                ('Remis w pucharze', {'non_field_errors': [
                    'W formacie pucharowym mecz nie może zakończyć się remisem.'
                ]}),
            ),
            401: UNAUTHORIZED,
            403: TOURNAMENT_OWNER_ONLY,
            404: NOT_FOUND,
            409: conflict(
                'turniej nie trwa lub wynik został już wprowadzony.',
                'Wyniki można wprowadzać tylko w trwającym turnieju.',
                'Wynik tego meczu został już wprowadzony.',
            ),
        },
    )
    @action(detail=True, methods=['post'], url_path='report-score')
    def report_score(self, request, pk=None):
        instance = self.get_object()
        with transaction.atomic():
            tournament = lock_tournament(instance.tournament_id)
            match = (
                Match.objects.select_for_update()
                .select_related('team_a', 'team_b')
                .get(pk=instance.pk)
            )
            match.tournament = tournament
            if tournament.status != Status.ONGOING:
                raise ConflictError('Wyniki można wprowadzać tylko w trwającym turnieju.')
            if match.status != Match.Status.SCHEDULED:
                raise ConflictError('Wynik tego meczu został już wprowadzony.')
            serializer = self.get_serializer(match, data=request.data)
            serializer.is_valid(raise_exception=True)
            match.score_a = serializer.validated_data['score_a']
            match.score_b = serializer.validated_data['score_b']
            if match.score_a != match.score_b:
                match.winner = match.team_a if match.score_a > match.score_b else match.team_b
            match.status = Match.Status.COMPLETED
            match.completed_at = timezone.now()
            match.save()
            progress = self._advance_tournament(tournament, match.round_number)
        for key, value in progress.items():
            setattr(match, key, value)
        return Response(MatchReportResultSerializer(match).data)

    def _advance_tournament(self, tournament, round_number):
        progress = {
            'round_completed': False,
            'next_round_created': False,
            'tournament_finished': False,
        }
        round_matches = tournament.matches.filter(round_number=round_number)
        progress['round_completed'] = not round_matches.filter(
            status=Match.Status.SCHEDULED
        ).exists()

        if tournament.format == Tournament.Format.ROUND_ROBIN:
            if not tournament.matches.filter(status=Match.Status.SCHEDULED).exists():
                progress['tournament_finished'] = True
        elif progress['round_completed']:
            winners = [m.winner for m in round_matches.select_related('winner').order_by('id')]
            advancing = winners
            if round_number == 1:
                played = {pk for m in round_matches for pk in (m.team_a_id, m.team_b_id)}
                advancing = [t for t in confirmed_seeds(tournament) if t.pk not in played] + winners
            if len(advancing) == 1:
                progress['tournament_finished'] = True
            else:
                Match.objects.bulk_create(
                    Match(tournament=tournament, round_number=round_number + 1, team_a=a, team_b=b)
                    for a, b in single_elimination_pairs(advancing)
                )
                progress['next_round_created'] = True

        if progress['tournament_finished']:
            tournament.status = Status.FINISHED
            tournament.save(update_fields=['status'])
        return progress
