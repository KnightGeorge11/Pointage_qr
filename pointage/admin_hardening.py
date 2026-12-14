"""Garde-fous transversaux de l'administration RH."""

from django.contrib import admin
from django.contrib import messages
from django.db import transaction
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from rest_framework.response import Response
from rest_framework import status as drf_status

from .models import CustomUser, Pointage, Scan, DemandeModification, AnomaliePointage, AnomalieTraitement, PointageAudit, JourFerie


def _is_rh(user):
    return bool(user and user.is_authenticated and (user.is_superuser or getattr(user, "role", None) == "admin"))

def _rh_module_permission(self, request): return _is_rh(request.user)
def _rh_view_permission(self, request, obj=None): return _is_rh(request.user)
def _rh_add_permission(self, request): return _is_rh(request.user)
def _rh_change_permission(self, request, obj=None): return _is_rh(request.user)
def _rh_delete_permission(self, request, obj=None): return _is_rh(request.user)

def _immutable_readonly_fields(self, request, obj=None):
    existing = getattr(self, "readonly_fields", ()) or ()
    concrete = tuple(field.name for field in self.model._meta.concrete_fields)
    return tuple(dict.fromkeys((*existing, *concrete)))

def _pointage_readonly_fields(self, request, obj=None):
    """Les champs calculés restent en lecture seule, mais les données du
    pointage existant doivent pouvoir être corrigées par le RH dans Jazzmin.

    Pointage.save() recalcule ensuite retard, durée travaillée, statut et
    heures supplémentaires à partir des valeurs modifiées.
    """
    return tuple(getattr(self, "readonly_fields", ()) or ())

def _no_add(self, request): return False
def _no_delete(self, request, obj=None): return False

def _remove_unsafe_pointage_actions(self):
    self.actions = [
        action for action in (getattr(self, "actions", []) or [])
        if action not in {"marquer_present", "marquer_retard", "marquer_absent", "supprimer_selection"}
    ]

def _custom_user_fieldsets(self, request, obj=None):
    return (
        ("Connexion", {"fields": ("username", "password")}),
        ("Identité", {"fields": ("first_name", "last_name", "email")}),
        ("Rôle & accès", {"fields": ("role", "is_active", "is_staff")}),
    )

def _custom_user_add_fieldsets(self, request):
    return (
        (None, {"classes": ("wide",), "fields": ("username", "password1", "password2")}),
        ("Identité", {"fields": ("first_name", "last_name", "email")}),
        ("Rôle & accès", {"fields": ("role", "is_active")}),
    )

def _custom_user_readonly_fields(self, request, obj=None): return ("is_staff",)




def _deny_pointage_delete_web(self): return False

def _deny_pointage_delete_api(self, request, *args, **kwargs):
    return Response({"detail": "Les pointages sont des traces immuables et ne peuvent pas être supprimés."}, status=drf_status.HTTP_403_FORBIDDEN)


def _pointage_delete_no_permission(self):
    """Anonyme -> comportement Django normal; authentifié -> 403 explicite."""
    if getattr(self.request.user, "is_authenticated", False):
        return HttpResponseForbidden("Les pointages sont des traces immuables et ne peuvent pas être supprimés.")
    return super(type(self), self).handle_no_permission()


@transaction.atomic
def _safe_request_action(self, request, pk, approve):
    """GET affiche une confirmation ; seul POST + CSRF change l'état."""
    demande = get_object_or_404(DemandeModification, pk=pk)
    if not _is_rh(request.user):
        self.message_user(request, "Permission refusée : validation RH requise.", level=messages.ERROR)
        return redirect("admin:index")
    action = "approuver" if approve else "refuser"
    if demande.statut != "en_attente":
        self.message_user(request, f"La demande #{pk} est déjà traitée.", level=messages.WARNING)
        return redirect("../../")
    if request.method == "GET":
        return render(request, "admin/pointage/demande/confirm_action.html", {
            "title": f"Confirmer : {action} la demande #{pk}", "demande": demande,
            "action": action, "opts": self.model._meta, "cancel_url": "../../",
        })
    if request.method != "POST":
        self.message_user(request, "Méthode HTTP non autorisée.", level=messages.ERROR)
        return redirect("../../")
    # Même chemin que le bouton de la fiche et l'action groupée (verrou de
    # ligne + revérification du statut), pour qu'aucun ne diverge.
    if approve:
        if self._approuver_atomiquement(request, demande):
            self.message_user(request, f"Demande #{pk} approuvée et appliquée.", level=messages.SUCCESS)
    else:
        demande.statut = "refusee"
        demande.traitee_par = request.user
        demande.date_traitement = timezone.now()
        demande.save(update_fields=("statut", "traitee_par", "date_traitement"))
        self.message_user(request, f"Demande #{pk} refusée.", level=messages.SUCCESS)
    return redirect("../../")

def _safe_approve(self, request, pk): return _safe_request_action(self, request, pk, True)
def _safe_refuse(self, request, pk): return _safe_request_action(self, request, pk, False)


def install():
    registry = admin.site._registry
    if Pointage not in registry:
        from . import admin as _pointage_admin  # noqa: F401
        registry = admin.site._registry

    protected_models = (Pointage, Scan, DemandeModification, AnomaliePointage, AnomalieTraitement, PointageAudit, JourFerie)
    for model in protected_models:
        model_admin = registry.get(model)
        if model_admin:
            cls = model_admin.__class__
            cls.has_module_permission = _rh_module_permission
            cls.has_view_permission = _rh_view_permission
            cls.has_add_permission = _rh_add_permission
            cls.has_change_permission = _rh_change_permission
            cls.has_delete_permission = _rh_delete_permission

    # Les scans, traitements et audits restent immuables. En revanche,
    # un pointage existant doit être corrigeable par un RH directement dans
    # Jazzmin : la classe PointageAdmin définit déjà les champs calculés
    # (retard, heures travaillées, H.Supp, dates système) en readonly.
    pointage_admin = registry.get(Pointage)
    if pointage_admin:
        cls = pointage_admin.__class__
        cls.get_readonly_fields = _pointage_readonly_fields
        cls.has_add_permission = _no_add
        cls.has_delete_permission = _no_delete

    for model in (Scan, AnomalieTraitement, PointageAudit):
        model_admin = registry.get(model)
        if model_admin:
            cls = model_admin.__class__
            cls.get_readonly_fields = _immutable_readonly_fields
            cls.has_add_permission = _no_add
            cls.has_delete_permission = _no_delete

    pointage_admin = registry.get(Pointage)
    if pointage_admin:
        _remove_unsafe_pointage_actions(pointage_admin)


    anomalie_admin = registry.get(AnomaliePointage)
    if anomalie_admin:
        cls = anomalie_admin.__class__
        cls.has_add_permission = _no_add
        cls.has_delete_permission = _no_delete
        cls.get_readonly_fields = _immutable_readonly_fields

    demande_admin = registry.get(DemandeModification)
    if demande_admin:
        cls = demande_admin.__class__
        cls.has_add_permission = _no_add
        cls.has_delete_permission = _no_delete
        cls.approuver_view = _safe_approve
        cls.refuser_view = _safe_refuse

    user_admin = registry.get(CustomUser)
    if user_admin:
        cls = user_admin.__class__
        cls.has_module_permission = _rh_module_permission
        cls.has_view_permission = _rh_view_permission
        cls.has_add_permission = _rh_add_permission
        cls.has_change_permission = _rh_change_permission
        # Le CRUD utilisateur reste disponible dans Jazzmin. La classe
        # CustomUserAdmin gère elle-même les protections de suppression et
        # la cohérence rôle -> accès admin.
    from . import views
    if hasattr(views, "PointageDeleteView"):
        views.PointageDeleteView.test_func = _deny_pointage_delete_web
        views.PointageDeleteView.handle_no_permission = _pointage_delete_no_permission
    if hasattr(views, "PointageViewSet"):
        views.PointageViewSet.destroy = _deny_pointage_delete_api


install()
