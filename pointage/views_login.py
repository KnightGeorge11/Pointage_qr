# pointage/views_login.py
from django.contrib.auth import authenticate, login, logout
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from . import login_throttle

MESSAGE_BLOQUE = (
    "Trop de tentatives de connexion échouées. Réessayez dans 15 minutes "
    "ou contactez l'administrateur."
)


@require_http_methods(["GET", "POST"])
def login_view(request):
    """
    Connexion unifiée :
    - admin / superuser  → Django admin (/admin/)
    - utilisateur normal → dashboard
    """

    if request.user.is_authenticated:
        return _redirect_after_login(request.user)

    error = None

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')

        if login_throttle.est_bloque(request, username):
            error = MESSAGE_BLOQUE
        else:
            user = authenticate(request, username=username, password=password)

            if user is not None:
                if user.is_active:
                    login_throttle.noter_succes(request, username)
                    login(request, user)
                    return _redirect_after_login(user)
                error = "Ce compte est désactivé."
            else:
                login_throttle.noter_echec(request, username)
                error = "Nom d'utilisateur ou mot de passe incorrect."

    return render(request, 'pointage/login.html', {
        'error': error,
    })


@require_http_methods(["GET", "POST"])
def logout_view(request):
    """Déconnexion (POST uniquement) et retour à la page de login.

    Un simple GET ne déconnecte plus : un lien ou une image piégée sur une
    autre page suffisait à déconnecter quelqu'un.
    """
    if request.method == 'POST':
        logout(request)
        return redirect('login')
    return redirect('dashboard' if request.user.is_authenticated else 'login')


def _redirect_after_login(user):
    """Redirige selon le rôle du compte."""
    if user.role == 'admin' or user.is_superuser:
        return redirect('/admin/')
    return redirect('dashboard')
