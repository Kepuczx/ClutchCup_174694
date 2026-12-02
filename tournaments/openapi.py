from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiResponse
from rest_framework import serializers


class DetailMessageSerializer(serializers.Serializer):
    detail = serializers.CharField()


class TokenErrorSerializer(serializers.Serializer):
    detail = serializers.CharField()
    code = serializers.CharField(required=False)
    messages = serializers.ListField(child=serializers.DictField(), required=False)


def detail_response(description, *examples):
    return OpenApiResponse(
        DetailMessageSerializer,
        description=description,
        examples=[
            OpenApiExample(name, value={'detail': message}, response_only=True)
            for name, message in examples
        ],
    )


def validation_response(description, *examples):
    return OpenApiResponse(
        OpenApiTypes.OBJECT,
        description=(
            f'{description} Treść: słownik `{{"<pole>": ["komunikat"]}}` '
            'lub `{"non_field_errors": ["komunikat"]}`.'
        ),
        examples=[
            OpenApiExample(name, value=value, response_only=True) for name, value in examples
        ],
    )


UNAUTHORIZED = OpenApiResponse(
    TokenErrorSerializer,
    description='Brak tokenu JWT albo token jest nieprawidłowy lub wygasł.',
    examples=[
        OpenApiExample(
            'Brak tokenu',
            value={'detail': 'Nie podano danych uwierzytelniających.'},
            response_only=True,
        ),
        OpenApiExample(
            'Nieważny token',
            value={'detail': 'Token jest niepoprawny lub wygasł', 'code': 'token_not_valid'},
            response_only=True,
        ),
    ],
)

NOT_FOUND = detail_response(
    'Obiekt nie istnieje albo jest niewidoczny dla bieżącego użytkownika.',
    ('Nie znaleziono', 'Nie znaleziono.'),
)

TOURNAMENT_OWNER_ONLY = detail_response(
    'Operacja zastrzeżona dla organizatora turnieju (lub administratora).',
    ('Nie organizator', 'Tylko organizator tego turnieju może wykonać tę operację.'),
)


def conflict(description, *messages):
    return detail_response(
        f'Konflikt ze stanem zasobu: {description}',
        *((message[:60].rstrip(' .'), message) for message in messages),
    )
