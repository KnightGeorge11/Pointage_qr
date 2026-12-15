import datetime
import json

from django import template
from django.core.serializers.json import DjangoJSONEncoder
from django.utils.safestring import mark_safe

register = template.Library()

@register.filter
def timedelta_format(td):
    """Formate un timedelta en 'XhXX'"""
    if td and isinstance(td, datetime.timedelta):
        total_seconds = int(td.total_seconds())
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        return f"{hours}h{minutes:02d}"
    return "0h00"

@register.filter
def timedelta_to_time(td):
    """Convertit un timedelta en objet time pour le filtre time:"""
    if td and isinstance(td, datetime.timedelta):
        total_seconds = int(td.total_seconds())
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        return datetime.time(hour=hours, minute=minutes)
    return datetime.time(0, 0)

@register.filter
def get_scan_by_type(scans, scan_type):
    """Récupère un scan spécifique par type"""
    if not scans:
        return None
    for scan in scans:
        if scan.type_scan == scan_type:
            return scan
    return None

@register.filter
def format_heure(value):
    """Formate un objet time ou retourne la valeur telle quelle"""
    if value is None:
        return "-"
    # Si c'est déjà une chaîne (comme "-" de default), on la retourne
    if isinstance(value, str):
        return value
    # Si c'est un objet time, on le formate
    if isinstance(value, datetime.time):
        return value.strftime('%H:%M')
    # Pour tout autre type, on tente de le convertir en chaîne
    return str(value)

@register.filter
def modulo(value, arg):
    """Filtre modulo"""
    try:
        return int(value) % arg
    except (ValueError, TypeError):
        return 0

@register.filter
def intdiv(value, arg):
    """Division entière"""
    try:
        return int(value) // arg
    except (ValueError, TypeError):
        return 0

_JS_ESCAPES = {ord('<'): '\\u003C', ord('>'): '\\u003E', ord('&'): '\\u0026'}


@register.filter
def tojs(value):
    """Valeur Python -> littéral JavaScript sûr dans un <script>.

    Remplace « |safe » sur des listes Python : le rendu Python d'une liste
    n'est du JS valide que par hasard, et une chaîne contenant « </script> »
    fermerait la balise. Les caractères < > & sont échappés comme le fait
    json_script de Django.
    """
    return mark_safe(json.dumps(value, cls=DjangoJSONEncoder).translate(_JS_ESCAPES))
