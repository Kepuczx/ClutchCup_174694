from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)

from tournaments.cbv_views import (
    JwtTokenObtainPairView,
    JwtTokenRefreshView,
    JwtTokenVerifyView,
)

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/token/', JwtTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/token/refresh/', JwtTokenRefreshView.as_view(), name='token_refresh'),
    path('api/token/verify/', JwtTokenVerifyView.as_view(), name='token_verify'),
    path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('api/docs/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
    path('api/redoc/', SpectacularRedocView.as_view(url_name='schema'), name='redoc'),
    path('tournaments/', include('tournaments.urls')),
]
