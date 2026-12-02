from decimal import Decimal

from django.db.models import Avg, Count, Max, Min, Q, Sum
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import generics
from rest_framework.exceptions import NotFound
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView, TokenVerifyView

from .models import Game, Tournament, TournamentRegistration
from .openapi import (
    UNAUTHORIZED,
    detail_response,
    validation_response,
)
from .serializers import (
    ChangePasswordSerializer,
    CurrentUserProfileSerializer,
    PlatformSummarySerializer,
    TokenPairResponseSerializer,
    TokenRefreshResponseSerializer,
    UserRegisterSerializer,
)

PROFILE_MISSING = detail_response(
    'Konto nie ma profilu użytkownika (np. utworzone przez `createsuperuser`).',
    ('Brak profilu', 'To konto nie ma profilu użytkownika.'),
)
EMPTY_TOKEN_FIELD = validation_response(
    'Brak wymaganego pola w treści żądania.',
    ('Brak pola', {'token': ['To pole jest wymagane.']}),
)

TOP_GAMES_LIMIT = 5


def money(value):
    return None if value is None else str(Decimal(value).quantize(Decimal('0.01')))


@extend_schema(
    tags=['Uwierzytelnianie'],
    summary='Logowanie (para tokenów JWT)',
    description=(
        'Zwraca token `access` (60 min) i `refresh` (7 dni) oraz dane użytkownika. Ładunek '
        'tokenu zawiera dodatkowe claims: `username`, `email` i `role` (`organizer`, '
        '`player` albo `null` dla konta bez profilu).'
    ),
    responses={
        200: TokenPairResponseSerializer,
        400: validation_response(
            'Brak loginu lub hasła.',
            ('Brak hasła', {'password': ['To pole jest wymagane.']}),
        ),
        401: detail_response(
            'Błędny login lub hasło albo nieaktywne konto.',
            ('Błędne dane', 'Nie znaleziono aktywnego konta dla podanych danych uwierzytelniających'),
        ),
    },
)
class JwtTokenObtainPairView(TokenObtainPairView):
    pass


@extend_schema(
    tags=['Uwierzytelnianie'],
    summary='Odświeżenie tokenu access',
    description='Wymienia ważny token `refresh` na nowy token `access` z tymi samymi claims.',
    responses={
        200: TokenRefreshResponseSerializer,
        400: validation_response('Brak pola `refresh`.'),
        401: UNAUTHORIZED,
    },
)
class JwtTokenRefreshView(TokenRefreshView):
    pass


@extend_schema(
    tags=['Uwierzytelnianie'],
    summary='Weryfikacja tokenu',
    description='Sprawdza podpis i ważność tokenu (`access` lub `refresh`). Ważny token: `{}`.',
    responses={
        200: OpenApiResponse(OpenApiTypes.OBJECT, description='Token jest ważny (pusta odpowiedź `{}`).'),
        400: EMPTY_TOKEN_FIELD,
        401: UNAUTHORIZED,
    },
)
class JwtTokenVerifyView(TokenVerifyView):
    pass


@extend_schema_view(post=extend_schema(
    tags=['Konto'],
    summary='Rejestracja konta',
    description=(
        'Tworzy konto `User` i profil `UserProfile` w jednej transakcji. Rola (`organizer` '
        'lub `player`) jest wybierana tylko tutaj i później nie da się jej zmienić przez API. '
        'Hasło przechodzi przez walidatory Django (`AUTH_PASSWORD_VALIDATORS`).'
    ),
    responses={
        201: UserRegisterSerializer,
        400: validation_response(
            'Zajęta nazwa użytkownika lub pseudonim, różne hasła albo za słabe hasło.',
            ('Hasła różne', {'password2': ['Hasła nie są identyczne.']}),
            ('Zajęty login', {'username': ['Ta nazwa użytkownika jest już zajęta.']}),
        ),
    },
))
class UserRegisterView(generics.CreateAPIView):
    serializer_class = UserRegisterSerializer
    permission_classes = (AllowAny,)


@extend_schema_view(
    get=extend_schema(
        tags=['Konto'],
        summary='Profil zalogowanego użytkownika',
        description='Dane konta i profilu oraz identyfikatory drużyn użytkownika.',
        responses={200: CurrentUserProfileSerializer, 401: UNAUTHORIZED, 404: PROFILE_MISSING},
    ),
    patch=extend_schema(
        tags=['Konto'],
        summary='Częściowa aktualizacja profilu',
        description=(
            'Zapisywalne są tylko `email`, `nickname` i `steam_id`. Wartości pól tylko do '
            'odczytu (np. `role`, `is_verified`) są ignorowane. `PUT` nie jest obsługiwany (405).'
        ),
        responses={
            200: CurrentUserProfileSerializer,
            400: validation_response(
                'Zajęty pseudonim lub SteamID albo niepoprawny format.',
                ('Zajęty pseudonim', {'nickname': ['Ten pseudonim jest już zajęty.']}),
            ),
            401: UNAUTHORIZED,
            404: PROFILE_MISSING,
        },
    ),
)
class CurrentUserProfileView(generics.RetrieveUpdateAPIView):
    serializer_class = CurrentUserProfileSerializer
    permission_classes = (IsAuthenticated,)
    http_method_names = ('get', 'patch', 'head', 'options')

    def get_object(self):
        profile = getattr(self.request.user, 'profile', None)
        if profile is None:
            raise NotFound('To konto nie ma profilu użytkownika.')
        return profile


class ChangePasswordView(generics.GenericAPIView):
    serializer_class = ChangePasswordSerializer
    permission_classes = (IsAuthenticated,)

    @extend_schema(
        tags=['Konto'],
        summary='Zmiana hasła',
        description=(
            'Wymaga podania aktualnego hasła. Nowe hasło przechodzi przez walidatory Django. '
            'Wydane wcześniej tokeny JWT pozostają ważne do wygaśnięcia.'
        ),
        responses={
            200: detail_response(
                'Hasło zostało zmienione.', ('Sukces', 'Hasło zostało zmienione.')
            ),
            400: validation_response(
                'Błędne aktualne hasło, różne nowe hasła lub za słabe nowe hasło.',
                ('Złe hasło', {'old_password': ['Aktualne hasło jest nieprawidłowe.']}),
            ),
            401: UNAUTHORIZED,
        },
    )
    def post(self, request):
        serializer = self.get_serializer(request.user, data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response({'detail': 'Hasło zostało zmienione.'})


class PlatformSummaryAPIView(APIView):
    permission_classes = (AllowAny,)

    @extend_schema(
        tags=['Statystyki'],
        summary='Statystyki platformy',
        description=(
            'Agregaty ORM (`Count`, `Sum`, `Avg`, `Min`, `Max`) liczone wyłącznie dla '
            'opublikowanych turniejów. Kwoty są stringami z dwoma miejscami po przecinku. '
            'Dla pustej bazy kwoty i średnie mają wartość `null`, a liczniki `0`.'
        ),
        responses={200: PlatformSummarySerializer},
    )
    def get(self, request):
        published = Tournament.objects.filter(is_published=True)

        by_status = dict.fromkeys(Tournament.Status.values, 0)
        for row in published.values('status').annotate(total=Count('id')):
            by_status[row['status']] = row['total']

        stats = published.aggregate(
            total=Count('id'),
            prize_total=Sum('prize_pool'),
            prize_avg=Avg('prize_pool'),
            prize_min=Min('prize_pool'),
            prize_max=Max('prize_pool'),
            fee_avg=Avg('entry_fee'),
            fee_min=Min('entry_fee'),
            fee_max=Max('entry_fee'),
            avg_max_teams=Avg('max_teams'),
        )

        registrations = TournamentRegistration.objects.filter(
            tournament__is_published=True
        ).aggregate(
            active=Count('id', filter=Q(status__in=TournamentRegistration.ACTIVE_STATUSES)),
            cancelled=Count('id', filter=Q(status=TournamentRegistration.Status.CANCELLED)),
        )

        top_games = (
            Game.objects.annotate(
                published_tournaments=Count(
                    'tournaments', filter=Q(tournaments__is_published=True)
                )
            )
            .filter(published_tournaments__gt=0)
            .order_by('-published_tournaments', 'name')[:TOP_GAMES_LIMIT]
        )

        avg_max_teams = stats['avg_max_teams']
        return Response(PlatformSummarySerializer({
            'tournaments_total': stats['total'],
            'tournaments_by_status': by_status,
            'prize_pool': {
                'total': money(stats['prize_total']),
                'avg': money(stats['prize_avg']),
                'min': money(stats['prize_min']),
                'max': money(stats['prize_max']),
            },
            'entry_fee': {
                'avg': money(stats['fee_avg']),
                'min': money(stats['fee_min']),
                'max': money(stats['fee_max']),
            },
            'avg_max_teams': None if avg_max_teams is None else round(avg_max_teams, 1),
            'registrations': registrations,
            'top_games': [
                {'game': game.name, 'tournaments': game.published_tournaments}
                for game in top_games
            ],
        }).data)
