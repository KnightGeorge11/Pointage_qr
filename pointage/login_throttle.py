"""Limitation des tentatives de connexion Web.

Après MAX_ECHECS_COMPTE échecs sur un même compte, ou MAX_ECHECS_IP échecs
depuis une même adresse (tous comptes confondus), la connexion est refusée
pendant FENETRE_SECONDES. Le seuil par adresse est plus large : plusieurs
agents peuvent partager une adresse (poste commun, proxy). Un succès remet
le compteur du compte à zéro.

Le compteur vit dans le cache Django. Avec plusieurs workers Gunicorn, le
cache doit être partagé (voir CACHE_DIR dans settings.py), sinon chaque worker
compte séparément.
"""

from django.conf import settings
from django.core.cache import cache

MAX_ECHECS_COMPTE = 5
MAX_ECHECS_IP = 30
FENETRE_SECONDES = 15 * 60


def _ip(request):
    # Derrière un proxy, REMOTE_ADDR est l'adresse du proxy : on ne fait
    # confiance à X-Forwarded-For que si NUM_PROXIES l'indique.
    num_proxies = getattr(settings, 'REST_FRAMEWORK', {}).get('NUM_PROXIES') or 0
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    if num_proxies and xff:
        adresses = [a.strip() for a in xff.split(',') if a.strip()]
        if adresses:
            return adresses[-min(num_proxies, len(adresses))]
    return request.META.get('REMOTE_ADDR', '')


def _cles(request, username):
    return (
        f'login_echecs:user:{(username or "").lower()}',
        f'login_echecs:ip:{_ip(request)}',
    )


def est_bloque(request, username) -> bool:
    cle_compte, cle_ip = _cles(request, username)
    return (cache.get(cle_compte) or 0) >= MAX_ECHECS_COMPTE or (cache.get(cle_ip) or 0) >= MAX_ECHECS_IP


def noter_echec(request, username) -> None:
    for cle in _cles(request, username):
        cache.add(cle, 0, FENETRE_SECONDES)
        try:
            cache.incr(cle)
        except ValueError:
            cache.set(cle, 1, FENETRE_SECONDES)


def noter_succes(request, username) -> None:
    cache.delete(_cles(request, username)[0])
