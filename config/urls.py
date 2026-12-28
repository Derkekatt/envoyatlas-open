"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from django.views.i18n import JavaScriptCatalog
from home.i18n_views import choose_language
from home.health_views import healthz
from home import notification_views, trust_views

urlpatterns = [
    path('healthz/', healthz, name='healthz'),
    path('robots.txt', trust_views.robots_txt, name='robots_txt'),
    path('sitemap.xml', trust_views.sitemap_xml, name='sitemap_xml'),
    # The site as an app on phones: manifest and service worker at the root.
    path('manifest.webmanifest', notification_views.manifest, name='web_manifest'),
    path('sw.js', notification_views.service_worker, name='service_worker'),
    path('.well-known/security.txt', trust_views.security_txt, name='security_txt'),
    path('csp-report/', trust_views.csp_report, name='csp_report'),
    path('i18n/setlang/', choose_language, name='set_language'),
    path('i18n/javascript/', JavaScriptCatalog.as_view(), name='javascript-catalog'),
    path('admin/', admin.site.urls),
    # The Discord bot: Discord's requests, account links and logins.
    path('', include('home.discord_urls')),
    path('accounts/', include('home.account_urls')),
    path('', include('home.info_urls')),
    path('', include('home.support_urls')),
    path('', include('home.report_urls')),
    path('', include('home.moderation_urls')),
    path('', include('home.social_urls')),
    path('', include('home.chat_urls')),
    path('', include('home.spectator_urls')),
    # Games against the computer, on the ordinary web service.
    path('', include('home.practice_urls')),
    path('', include('home.media_urls')),
    path('', include('home.urls')),
]
