from rest_framework.permissions import SAFE_METHODS, BasePermission

from .models import Tournament, UserProfile


def user_role(user):
    profile = getattr(user, 'profile', None)
    return profile.role if profile else None


def is_staff(user):
    return bool(user and user.is_authenticated and user.is_staff)


class IsAdminOrReadOnly(BasePermission):
    message = 'Tylko administrator może modyfikować ten zasób.'

    def has_permission(self, request, view):
        return request.method in SAFE_METHODS or is_staff(request.user)


class IsOrganizerOrReadOnly(BasePermission):
    message = 'Tylko użytkownik z rolą organizatora może tworzyć turnieje.'

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True
        return user_role(request.user) == UserProfile.Role.ORGANIZER


class IsPlayer(BasePermission):
    message = 'Tylko użytkownik z rolą gracza może tworzyć drużyny.'

    def has_permission(self, request, view):
        return user_role(request.user) == UserProfile.Role.PLAYER


class IsTournamentOwner(BasePermission):
    message = 'Tylko organizator tego turnieju może wykonać tę operację.'

    def has_object_permission(self, request, view, obj):
        tournament = obj if isinstance(obj, Tournament) else obj.tournament
        return is_staff(request.user) or tournament.organizer_id == request.user.pk


class IsTeamCaptain(BasePermission):
    message = 'Tylko kapitan drużyny może ją modyfikować.'

    def has_object_permission(self, request, view, obj):
        return request.method in SAFE_METHODS or obj.captain_id == request.user.pk


class IsRegistrationParty(BasePermission):
    message = (
        'Tylko kapitan zgłoszonej drużyny lub organizator turnieju może anulować '
        'to zgłoszenie.'
    )

    def has_object_permission(self, request, view, obj):
        user_pk = request.user.pk
        return obj.team.captain_id == user_pk or obj.tournament.organizer_id == user_pk
