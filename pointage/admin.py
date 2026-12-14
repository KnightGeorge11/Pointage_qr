# pointage/admin.py - Version complète avec tous les filtres UI

from django.contrib import admin
from django.contrib.admin import SimpleListFilter
from django.contrib.auth.models import Group
from django.utils.safestring import mark_safe
from django.utils.html import format_html
from django.urls import path, reverse
from django.http import HttpResponse, HttpResponseRedirect
from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import UserCreationForm, UserChangeForm
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from django.shortcuts import render, get_object_or_404, redirect
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
import json
import logging
from .models import (
    Employe, Site, Pointage, Scan, Poste, JourFerie, ConfigurationPointage,
    CustomUser, DemandeModification,
    AnomaliePointage, AnomalieTraitement, PointageAudit,
)
from .anomalies import marquer_traitee, marquer_cloturee
from .forms import PointageForm, ConfigurationPointageForm, JourFerieForm
from .utils import excel_safe, heures_sup_payables
from .anomaly_correction import corriger_pointage_anomalie, snapshot_pointage
from .views import employe_detail_view
import uuid
from datetime import timedelta, datetime

logger = logging.getLogger(__name__)
from collections import defaultdict
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter


# ============================================================
# FILTRES EXACTEMENT COMME L'INTERFACE UTILISATEUR
# ============================================================

class DateInputFilterMixin:
    """Filtre admin affichant un champ <input type="date"> au lieu d'une liste
    de choix prédéfinis, pour permettre une date arbitraire (comme dans l'UI).

    IMPORTANT : SimpleListFilter n'affiche la sidebar / n'appelle queryset()
    que si has_output() renvoie True. Par défaut has_output() renvoie
    `len(self.lookup_choices) > 0`, donc avec lookups() vide (nécessaire ici
    puisqu'on ne veut pas de liste de choix), Django ignore silencieusement
    le filtre. On force donc has_output() à True.
    """
    template = 'admin/pointage/date_input_filter.html'

    def lookups(self, request, model_admin):
        return ()

    def has_output(self):
        return True

    def choices(self, changelist):
        hidden_fields = [
            (key, value) for key, value in changelist.params.items()
            if key != self.parameter_name
        ]
        yield {
            'value': self.value() or '',
            'parameter_name': self.parameter_name,
            'hidden_fields': hidden_fields,
            'reset_query_string': changelist.get_query_string(remove=[self.parameter_name]),
        }


class DateDebutFilter(DateInputFilterMixin, SimpleListFilter):
    """Date début - retourne les pointages à partir de cette date (incluse)."""
    title = 'Date début'
    parameter_name = 'date_debut'

    def queryset(self, request, queryset):
        value = self.value()
        if not value:
            return queryset
        try:
            date_debut = datetime.strptime(value, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            return queryset
        # date_pointage est un DateField (pas DateTimeField) : gte est déjà
        # inclusif sur la journée entière, aucun souci de fuseau horaire ici.
        return queryset.filter(date_pointage__gte=date_debut)


class DateFinFilter(DateInputFilterMixin, SimpleListFilter):
    """Date fin - retourne les pointages jusqu'à cette date (incluse)."""
    title = 'Date fin'
    parameter_name = 'date_fin'

    def queryset(self, request, queryset):
        value = self.value()
        if not value:
            return queryset
        try:
            date_fin = datetime.strptime(value, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            return queryset
        return queryset.filter(date_pointage__lte=date_fin)


class EmployeFilter(SimpleListFilter):
    """Employé - comme dans l'UI"""
    title = 'Employé'
    parameter_name = 'employe'

    def lookups(self, request, model_admin):
        employes = Employe.objects.filter(actif=True).order_by('nom', 'prenom')
        return [(str(e.id), f"{e.prenom} {e.nom} ({e.matricule})") for e in employes]

    def queryset(self, request, queryset):
        if self.value():
            try:
                return queryset.filter(employe_id=int(self.value()))
            except (ValueError, TypeError):
                return queryset
        return queryset


class SiteFilter(SimpleListFilter):
    """Site - comme dans l'UI"""
    title = 'Site'
    parameter_name = 'site'

    def lookups(self, request, model_admin):
        sites = Site.objects.all().order_by('nom')
        return [(str(s.id), s.nom) for s in sites]

    def queryset(self, request, queryset):
        if self.value():
            try:
                return queryset.filter(site_id=int(self.value()))
            except (ValueError, TypeError):
                return queryset
        return queryset


class PeriodeTypeFilter(SimpleListFilter):
    """Type de période - comme dans l'UI (Jour/Nuit)"""
    title = 'Type de période'
    parameter_name = 'periode_type'

    def lookups(self, request, model_admin):
        return [
            ('jour', 'Jour'),
            ('nuit', 'Nuit (Gardes)'),
        ]

    def queryset(self, request, queryset):
        if self.value() == 'jour':
            return queryset.filter(type_journee='normal')
        if self.value() == 'nuit':
            return queryset.filter(type_journee='garde')
        return queryset


class PointageIncompletFilter(SimpleListFilter):
    """
    Pointages jamais clôturés (heure_depart manquante) d'un JOUR PRÉCÉDENT
    — jamais d'aujourd'hui, où une entrée sans sortie est encore normale
    (la journée n'est simplement pas finie). Un pointage matin/après-midi
    d'hier ou avant, resté ouvert, ne bloque jamais rien automatiquement
    (le jour suivant repart toujours à zéro) et restait donc invisible sauf
    recherche manuelle — ce filtre le rend enfin repérable directement
    depuis la liste existante, sans nouvelle page.
    """
    title = 'Pointages incomplets'
    parameter_name = 'incomplet'

    def lookups(self, request, model_admin):
        return [
            ('oui', 'Incomplets (jours précédents)'),
        ]

    def queryset(self, request, queryset):
        if self.value() == 'oui':
            return queryset.filter(
                heure_arrivee__isnull=False,
                heure_depart__isnull=True,
                date_pointage__lt=timezone.localdate(),
            )
        return queryset


# ============================================================
# CUSTOM USER
# ============================================================

@admin.register(CustomUser)
class CustomUserAdmin(UserAdmin):
    """Administration complète et sûre des comptes applicatifs.

    Les formulaires Django dédiés sont utilisés explicitement afin que les
    mots de passe soient toujours traités par set_password()/hashage Django.
    Un compte role='user' peut se connecter à l'application sans avoir accès
    à Jazzmin ; seul role='admin' (ou superuser) donne accès à l'administration.
    """
    form = UserChangeForm
    add_form = UserCreationForm

    list_display = (
        'username', 'email', 'first_name', 'last_name',
        'role', 'is_active', 'is_staff',
    )
    list_filter = ('role', 'is_active', 'is_staff')
    search_fields = ('username', 'email', 'first_name', 'last_name')
    ordering = ('username',)

    fieldsets = UserAdmin.fieldsets + (
        ('Rôle & accès', {'fields': ('role',)}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        ('Rôle & accès', {'fields': ('role', 'is_active')}),
    )

    def get_form(self, request, obj=None, **kwargs):
        # UserAdmin choisit normalement add_form pour une création. On le
        # force explicitement pour éviter qu'un garde-fou admin ultérieur ou
        # une surcharge ne fasse passer la création par un ModelForm brut.
        if obj is None:
            kwargs['form'] = self.add_form
        else:
            kwargs['form'] = self.form
        return super().get_form(request, obj, **kwargs)

    def save_model(self, request, obj, form, change):
        # Ne jamais accepter un mot de passe brut provenant d'un ModelForm.
        # UserCreationForm/UserChangeForm gèrent eux-mêmes set_password().
        obj.is_staff = obj.role == 'admin'
        if not change:
            obj.is_superuser = False
        elif obj.pk == request.user.pk:
            # Le compte actuellement connecté reste administrateur.
            obj.role = 'admin'
            obj.is_staff = True
            obj.is_superuser = request.user.is_superuser
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        """Autorise la suppression des comptes ordinaires uniquement.

        Le compte actuellement connecté et les superutilisateurs restent
        protégés. Avec obj=None, Django vérifie seulement l'accès à l'action
        de suppression en masse ; la protection individuelle est donc aussi
        appliquée dans delete_queryset().
        """
        if not request.user.is_authenticated or not request.user.is_staff:
            return False
        if obj is None:
            return True
        if obj.pk == request.user.pk or obj.is_superuser:
            return False
        return True

    def delete_queryset(self, request, queryset):
        """Empêche la suppression en masse du compte courant ou d'un superuser."""
        protected = queryset.filter(
            Q(pk=request.user.pk) | Q(is_superuser=True)
        )
        if protected.exists():
            raise PermissionDenied(
                "Le compte actuellement connecté et les superutilisateurs "
                "ne peuvent pas être supprimés depuis l'administration."
            )
        queryset.delete()


# ============================================================
# POSTE
# ============================================================

@admin.register(Poste)
class PosteAdmin(admin.ModelAdmin):
    list_display = ('nom', 'description', 'couleur_display')
    search_fields = ('nom', 'description')
    ordering = ('nom',)

    def couleur_display(self, obj):
        return format_html(
            '<span style="display:inline-block;width:20px;height:20px;'
            'background-color:{};border:1px solid rgba(255,255,255,.2);'
            'border-radius:4px;vertical-align:middle;margin-right:6px"></span>{}',
            obj.couleur, obj.couleur
        )
    couleur_display.short_description = 'Couleur'


# ============================================================
# SITE
# ============================================================

@admin.register(ConfigurationPointage)
class ConfigurationPointageAdmin(admin.ModelAdmin):
    """Réglages horaires globaux, éditables par le RH depuis Jazzmin.

    Une seule configuration existe. Elle définit les horaires de référence
    lorsque le site ne fournit pas une valeur spécifique.
    """
    form = ConfigurationPointageForm
    list_display = (
        'heure_debut_systeme',
        'heure_fin_systeme',
        'heure_bascule_apres_midi',
        'heure_debut_garde',
        'heure_fin_garde',
        'tolerance_minutes_defaut',
        'seuil_depart_anticipe_minutes_defaut',
        'duree_journee_reference',
    )
    fieldsets = (
        ('Fenêtre générale de pointage', {
            'fields': (
                'heure_debut_systeme',
                'heure_fin_systeme',
                'heure_bascule_apres_midi',
            ),
            'description': (
                'Définissez ici la plage horaire pendant laquelle les scans '
                'normaux sont autorisés et l’heure qui sépare matin et après-midi.'
            ),
        }),
        ('Horaires de garde par défaut', {
            'fields': ('heure_debut_garde', 'heure_fin_garde'),
            'description': (
                'Ces horaires sont utilisés par les sites qui ne définissent '
                'pas leur propre plage de garde. Une fin plus tôt que le début '
                'correspond à une garde qui traverse minuit.'
            ),
        }),
        ('Règles de retard et de sortie', {
            'fields': (
                'tolerance_minutes_defaut',
                'seuil_depart_anticipe_minutes_defaut',
            ),
            'description': (
                'Valeurs appliquées par défaut aux sites qui ne possèdent pas '
                'leur propre réglage.'
            ),
        }),
        ('Référence du temps de travail', {
            'fields': ('duree_journee_reference',),
            'description': (
                'Durée utilisée par les synthèses et exports pour comparer '
                'le temps réellement travaillé à une journée de référence.'
            ),
        }),
    )

    def changelist_view(self, request, extra_context=None):
        """La configuration est un singleton : ouvrir directement son formulaire."""
        configuration = ConfigurationPointage.get_solo()
        return redirect(
            'admin:pointage_configurationpointage_change',
            object_id=configuration.pk,
        )

    def has_delete_permission(self, request, obj=None):
        return False

    # Les horaires sont précisément la configuration que l'administrateur
    # doit pouvoir modifier depuis Jazzmin.
    readonly_fields = ()

    def get_readonly_fields(self, request, obj=None):
        return ()

    def has_module_permission(self, request):
        return request.user.is_active and (
            request.user.is_superuser
            or getattr(request.user, 'role', None) == 'admin'
            or getattr(request.user, 'is_staff', False)
        )

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        if not self.has_module_permission(request):
            return False
        return not ConfigurationPointage.objects.exists()



@admin.register(JourFerie)
class JourFerieAdmin(admin.ModelAdmin):
    form = JourFerieForm
    list_display = ('date', 'nom', 'actif')
    list_filter = ('actif',)
    search_fields = ('nom',)
    ordering = ('date',)
    date_hierarchy = 'date'

    fieldsets = (
        ('Informations du jour férié', {
            'fields': ('date', 'nom', 'actif'),
            'description': (
                'Déclarez le jour férié et indiquez s’il doit être pris en compte '
                'dans le calcul des heures supplémentaires.'
            ),
        }),
    )


@admin.register(Site)
class SiteAdmin(admin.ModelAdmin):
    list_display = (
        'nom', 'adresse',
        'heure_ouverture_matin', 'heure_fermeture_matin',
        'heure_debut_garde', 'heure_fin_garde',
    )
    search_fields = ('nom', 'adresse')
    fieldsets = (
        ('Site', {'fields': ('nom', 'adresse')}),
        ('Horaire du matin', {
            'fields': ('heure_ouverture_matin', 'heure_fermeture_matin'),
            'description': 'Plage normale de la matinée pour ce site.',
        }),
        ('Horaire de l’après-midi', {
            'fields': ('heure_ouverture_apres_midi', 'heure_fermeture_apres_midi'),
            'description': 'Plage normale de l’après-midi pour ce site.',
        }),
        ('Horaire de garde du site', {
            'fields': ('heure_debut_garde', 'heure_fin_garde'),
            'description': (
                'Optionnel. Si vous laissez les deux champs vides, le site '
                'utilise les horaires de garde définis dans Configuration du pointage.'
            ),
        }),
        ('Tolérance et départ anticipé', {
            'fields': ('tolerance_minutes', 'seuil_depart_anticipe_minutes'),
            'description': (
                'Optionnel. Laisser vide pour utiliser les valeurs globales '
                'de Configuration du pointage.'
            ),
        }),
    )


# ============================================================
# EMPLOYÉ
# ============================================================

@admin.register(Employe)
class EmployeAdmin(admin.ModelAdmin):
    list_display = ('matricule_detail', 'nom', 'prenom', 'get_poste', 'email', 'telephone', 'actif', 'heures_supplementaires_autorisees', 'qr_code_preview', 'fiche_admin', 'date_creation')
    list_display_links = ('matricule_detail',)
    list_filter = ('poste', 'actif', 'heures_supplementaires_autorisees', 'date_creation')
    list_editable = ('heures_supplementaires_autorisees',)
    search_fields = ('nom', 'prenom', 'matricule', 'poste__nom', 'email', 'telephone')
    readonly_fields = ('qr_code_token', 'date_creation', 'qr_code_display', 'info_qr_code', 'lien_pointages')
    ordering = ('matricule',)
    actions = ['regenerer_qr_codes', 'activer_employes', 'desactiver_employes']

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                '<path:object_id>/detail/',
                self.admin_site.admin_view(self.detail_view),
                name='pointage_employe_detail',
            ),
        ]
        return custom + urls

    def detail_view(self, request, object_id):
        # Cette vue métier est rendue dans le shell Jazzmin. Une vue Django
        # classique ne reçoit pas automatiquement le contexte AdminSite
        # (available_apps, navigation, titre, etc.). Sans ce contexte,
        # Jazzmin ne peut pas construire sa sidebar sur cette URL custom.
        request._employe_detail_template = 'admin/pointage/employe_detail.html'
        request._employe_detail_admin_context = self.admin_site.each_context(request)
        request.current_app = self.admin_site.name
        return employe_detail_view(request, object_id)

    def matricule_detail(self, obj):
        if not obj or not obj.pk:
            return obj.matricule if obj else '—'
        url = reverse('admin:pointage_employe_detail', args=[obj.pk])
        return format_html(
            '<a href="{}" style="font-weight:600;text-decoration:none;">{}</a>',
            url, obj.matricule,
        )
    matricule_detail.short_description = 'Matricule'
    matricule_detail.admin_order_field = 'matricule'

    def fiche_admin(self, obj):
        if not obj or not obj.pk:
            return '—'
        url = reverse('admin:pointage_employe_detail', args=[obj.pk])
        return format_html(
            '<a href="{}" class="button" style="text-decoration:none;">'
            '<i class="fas fa-eye"></i> Voir la fiche</a>',
            url,
        )
    fiche_admin.short_description = 'Fiche'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('poste')

    fieldsets = (
        ('Informations personnelles', {
            'fields': ('nom', 'prenom', 'matricule', 'poste', 'actif', 'heures_supplementaires_autorisees')
        }),
        ('Contact', {
            'fields': ('email', 'telephone'),
            'description': 'Facultatif — utilisé uniquement pour joindre l\'employé, jamais pour l\'identification (le matricule/QR reste la seule identité de pointage).',
        }),
        ('Historique de pointage', {
            'fields': ('lien_pointages',),
        }),
        ('QR Code', {
            'fields': ('info_qr_code', 'qr_code_display', 'qr_code_token'),
            'classes': ('wide',),
        }),
        ('Dates', {
            'fields': ('date_creation',),
            'classes': ('collapse',),
        }),
    )

    def qr_code_preview(self, obj):
        if obj.qr_code:
            return format_html(
                '<a href="{}" target="_blank">'
                '<img src="{}" width="40" height="40" '
                'style="border:1px solid rgba(255,255,255,.15);border-radius:4px;">'
                '</a>',
                obj.qr_code.url, obj.qr_code.url
            )
        return mark_safe('<span style="color:#f87171;font-size:12px;">Non généré</span>')
    qr_code_preview.short_description = 'QR Code'

    def qr_code_display(self, obj):
        if obj.qr_code:
            return format_html(
                '<div style="text-align:center;margin:20px 0;">'
                '<div style="margin-bottom:12px;font-weight:600;color:#e8eaf0;">QR Code</div>'
                '<img src="{}" width="220" height="220" '
                'style="border:3px solid #4f8ef7;border-radius:10px;padding:10px;background:white;">'
                '</div>',
                obj.qr_code.url
            )
        return mark_safe('<div style="color:#f87171;padding:14px;text-align:center;">Non généré</div>')
    qr_code_display.short_description = 'Visualisation QR Code'

    def info_qr_code(self, obj):
        if obj.qr_code:
            return format_html(
                '<div style="background:rgba(79,142,247,.08);padding:16px;border-radius:8px;'
                'border:1px solid rgba(79,142,247,.2);margin-bottom:14px;">'
                '<h4 style="margin-top:0;color:#4f8ef7;font-size:13px;font-weight:600;">QR Code</h4>'
                '<code style="background:rgba(255,255,255,.07);padding:6px 10px;border-radius:5px;'
                'font-size:12px;color:#e8eaf0;display:inline-block;margin-bottom:14px;">'
                'EMPLOYE:{}:{}</code>'
                '<div style="display:flex;gap:8px;flex-wrap:wrap;">'
                '<a href="{}" download class="button" style="text-decoration:none;">Télécharger</a>'
                '<a href="{}" target="_blank" class="button" style="text-decoration:none;">Ouvrir</a>'
                '<button type="submit" name="_generate_qr" value="1" class="button" '
                'style="background:#28a745;border-color:#28a745;">Régénérer</button>'
                '</div></div>',
                obj.matricule, obj.qr_code_token, obj.qr_code.url, obj.qr_code.url
            )
        return mark_safe(
            '<div style="background:rgba(251,191,36,.08);padding:14px;border-radius:8px;'
            'border:1px solid rgba(251,191,36,.2);">'
            '<button type="submit" name="_generate_qr" value="1" class="button" '
            'style="background:#4f8ef7;border-color:#4f8ef7;color:white;">Générer QR Code</button>'
            '</div>'
        )
    info_qr_code.short_description = 'Actions QR Code'

    def get_poste(self, obj):
        return obj.poste.nom if obj.poste else "Non défini"
    get_poste.short_description = 'Poste'

    def lien_pointages(self, obj):
        if not obj or not obj.pk:
            return mark_safe('<span style="color:#8b93a7;font-size:12px;">Disponible après la création de l\'employé.</span>')
        count = obj.pointages.count()
        url = reverse('admin:pointage_pointage_changelist') + f'?employe__id__exact={obj.pk}'
        return format_html(
            '<div style="display:flex;align-items:center;gap:12px;">'
            '<a href="{}" class="button" style="text-decoration:none;background:#4f8ef7;'
            'border-color:#4f8ef7;color:white;">Voir tous les pointages ({})</a>'
            '</div>',
            url, count
        )
    lien_pointages.short_description = 'Pointages de cet employé'

    def response_change(self, request, obj):
        if "_generate_qr" in request.POST:
            obj.qr_code_token = uuid.uuid4()
            obj.generer_qr_code()
            obj.save()
            self.message_user(request, "✅ QR code régénéré avec succès !", messages.SUCCESS)
            return HttpResponseRedirect(".")
        return super().response_change(request, obj)

    def regenerer_qr_codes(self, request, queryset):
        count = 0
        for employe in queryset:
            employe.qr_code_token = uuid.uuid4()
            employe.generer_qr_code()
            employe.save()
            count += 1
        self.message_user(request, f"✅ {count} QR code(s) régénéré(s).", messages.SUCCESS)
    regenerer_qr_codes.short_description = "🔄 Régénérer les QR codes"

    def activer_employes(self, request, queryset):
        updated = queryset.update(actif=True)
        self.message_user(request, f"✅ {updated} employé(s) activé(s).", messages.SUCCESS)
    activer_employes.short_description = "✅ Activer"

    def desactiver_employes(self, request, queryset):
        updated = queryset.update(actif=False)
        self.message_user(request, f"⛔ {updated} employé(s) désactivé(s).", messages.SUCCESS)
    desactiver_employes.short_description = "⛔ Désactiver"


# ============================================================
# POINTAGE - AVEC FILTRES EXACTEMENT COMME L'UI
# ============================================================

@admin.register(Pointage)
class PointageAdmin(admin.ModelAdmin):
    change_list_template = "admin/pointage/pointage_changelist.html"

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                '<path:object_id>/detail/',
                self.admin_site.admin_view(self.detail_view),
                name='pointage_pointage_detail',
            ),
        ]
        return custom + urls

    def detail_view(self, request, object_id):
        pointage = get_object_or_404(
            Pointage.objects.select_related('employe', 'site', 'heures_supplementaires_autorisees_par')
            .prefetch_related('scans__site'),
            pk=object_id,
        )
        context = {
            **self.admin_site.each_context(request),
            'title': pointage.get_display_name(),
            'pointage': pointage,
            'scans': pointage.scans.select_related('site').order_by('timestamp'),
            'change_url': reverse('admin:pointage_pointage_change', args=[pointage.pk]),
            'list_url': reverse('admin:pointage_pointage_changelist'),
        }
        return render(request, 'admin/pointage/pointage_detail.html', context)

    def get_queryset(self, request):
        # Évite le N+1 : 'employe' et 'site' sont affichés sur CHAQUE ligne
        # de list_display, sans ça la liste (souvent la plus volumineuse du
        # projet) déclenche 2 requêtes SQL supplémentaires par ligne affichée
        # au lieu d'une seule requête groupée.
        return super().get_queryset(request).select_related('employe', 'site')
    
    def save_model(self, request, obj, form, change):
        """Trace les corrections directes de pointage effectuées depuis Jazzmin."""
        avant = None
        if change and obj.pk:
            original = Pointage.objects.select_related('employe', 'site').get(pk=obj.pk)
            avant = snapshot_pointage(original)

        super().save_model(request, obj, form, change)

        if change and avant is not None:
            apres = snapshot_pointage(obj)
            if avant != apres:
                PointageAudit.objects.create(
                    pointage=obj,
                    administrateur=request.user,
                    action=PointageAudit.ACTION_UPDATE,
                    avant=avant,
                    apres=apres,
                    motif=(obj.notes or '').strip() or 'Modification effectuée depuis Jazzmin.',
                )

    list_display = [
        'employe',
        'date_pointage',
        'periode',
        'type_journee',
        'heure_arrivee',
        'heure_depart',
        'site',
        'statut',
        'get_retard_display',
        'get_heures_display',
    ]
    
    # ============================================================
    # FILTRES EXACTEMENT COMME L'INTERFACE UTILISATEUR
    # ============================================================
    list_filter = [
        DateDebutFilter,      # Date début
        DateFinFilter,        # Date fin
        EmployeFilter,        # Employé
        SiteFilter,           # Site
        PeriodeTypeFilter,    # Type de période (Jour/Nuit)
        PointageIncompletFilter,  # Pointages jamais clôturés (jours précédents)
    ]
    
    search_fields = [
        'employe__nom',
        'employe__prenom',
        'employe__matricule',
        'site__nom',
    ]
    
    # Les informations de validation des H.S. appartiennent au pointage,
    # mais ne doivent jamais être modifiées comme un simple champ.
    # Leur gestion passe par les actions RH dédiées de overtime_admin.py.
    readonly_fields = (
        'retard', 'heures_travaillees', 'heures_supplementaires',
        'heures_supplementaires_autorisees',
        'heures_supplementaires_autorisees_par',
        'date_autorisation_heures_supplementaires',
        'motif_autorisation_heures_supplementaires',
        'date_creation', 'date_modification',
    )
    fieldsets = (
        ('Informations du pointage', {
            'fields': (
                'employe', 'site', 'date_pointage', 'date_depart',
                'periode', 'type_journee', 'heure_arrivee', 'heure_depart',
                'statut', 'notes',
            ),
        }),
        ('Calculs du pointage', {
            'fields': ('retard', 'heures_travaillees', 'heures_supplementaires'),
        }),
        ('Validation des heures supplémentaires', {
            'description': (
                "La validation ou la révocation des heures supplémentaires "
                "se fait uniquement avec les actions RH de la liste des pointages."
            ),
            'fields': (
                'heures_supplementaires_autorisees',
                'heures_supplementaires_autorisees_par',
                'date_autorisation_heures_supplementaires',
                'motif_autorisation_heures_supplementaires',
            ),
        }),
        ('Traçabilité', {
            'fields': ('date_creation', 'date_modification'),
        }),
    )
    date_hierarchy = 'date_pointage'
    
    # ============================================================
    # CHAMPS PERSONNALISÉS
    # ============================================================
    
    def get_retard_display(self, obj):
        if obj.retard and obj.retard.total_seconds() > 0:
            minutes = obj.get_retard_minutes()
            if minutes >= 30:
                return format_html(
                    '<span style="background:#FEE2E2;color:#B91C1C;padding:2px 10px;border-radius:9999px;font-weight:600;font-size:10px;">⚠️ {} min</span>',
                    minutes
                )
            return f"{minutes} min"
        return "—"
    get_retard_display.short_description = "Retard"
    
    def get_heures_display(self, obj):
        if obj.heures_travaillees and obj.heures_travaillees.total_seconds() > 0:
            total_seconds = obj.heures_travaillees.total_seconds()
            hours = int(total_seconds // 3600)
            minutes = int((total_seconds % 3600) // 60)
            return f"{hours}h{minutes:02d}"
        return "—"
    get_heures_display.short_description = "Heures travaillées"
    
    # ============================================================
    # ACTIONS EN MASSE
    # ============================================================
    
    actions = ['marquer_present', 'marquer_retard', 'marquer_absent', 'supprimer_selection']
    
    @transaction.atomic
    def marquer_present(self, request, queryset):
        queryset = queryset.select_for_update()
        count = queryset.count()
        for pointage in queryset:
            pointage.statut = 'present'
            pointage.save()
        self.message_user(request, f"✅ {count} pointage(s) marqué(s) comme présent.")
    marquer_present.short_description = "✅ Marquer comme présent"
    
    @transaction.atomic
    def marquer_retard(self, request, queryset):
        queryset = queryset.select_for_update()
        count = queryset.count()
        for pointage in queryset:
            pointage.statut = 'retard'
            pointage.save()
        self.message_user(request, f"⚠️ {count} pointage(s) marqué(s) comme retard.")
    marquer_retard.short_description = "⚠️ Marquer comme retard"
    
    @transaction.atomic
    def marquer_absent(self, request, queryset):
        queryset = queryset.select_for_update()
        count = queryset.count()
        for pointage in queryset:
            pointage.statut = 'absent'
            pointage.save()
        self.message_user(request, f"❌ {count} pointage(s) marqué(s) comme absent.")
    marquer_absent.short_description = "❌ Marquer comme absent"
    
    def supprimer_selection(self, request, queryset):
        count = queryset.count()
        if count > 0:
            queryset.delete()
            self.message_user(request, f"🗑️ {count} pointage(s) supprimé(s).")
    supprimer_selection.short_description = "🗑️ Supprimer"
    
    # ============================================================
    # CHANGELIST VIEW
    # ============================================================
    
    def changelist_view(self, request, extra_context=None):
        # 'cards_page' est un paramètre de pagination propre à la vue
        # "Cartes" ci-dessous. Django's ChangeList interprète tout paramètre
        # GET non reconnu (hors recherche/tri/pagination native/list_filter)
        # comme un lookup de champ à appliquer au queryset -> il faut donc
        # le retirer AVANT de construire le ChangeList, sous peine de
        # IncorrectLookupParameters ("Cannot resolve keyword 'cards_page'").
        # 'export_excel' subit exactement le même problème que 'cards_page'
        # ci-dessus (paramètre applicatif, pas un lookup de champ) : il doit
        # être retiré de request.GET AVANT la construction du ChangeList,
        # sous peine du même IncorrectLookupParameters
        # ("Cannot resolve keyword 'export_excel' into field").
        export_excel_requested = 'export_excel' in request.GET

        cards_page_value = request.GET.get('cards_page')
        if 'cards_page' in request.GET or export_excel_requested:
            cleaned_get = request.GET.copy()
            cleaned_get.pop('cards_page', None)
            cleaned_get.pop('export_excel', None)
            request.GET = cleaned_get

        cl = self.get_changelist_instance(request)
        queryset = cl.get_queryset(request)

        if export_excel_requested:
            return self.export_excel(request, queryset)
        
        total = queryset.count()
        presents = queryset.filter(statut='present').count()
        retards = queryset.filter(statut='retard').count()
        absents = queryset.filter(statut='absent').count()
        
        extra_context = extra_context or {}
        extra_context.update({
            'total': total,
            'presents_count': presents,
            'retards_count': retards,
            'absents_count': absents,
            'jours_cards': self._build_jours_cards(queryset, cards_page_value),
        })
        
        return super().changelist_view(request, extra_context=extra_context)

    def _build_jours_cards(self, queryset, cards_page_value):
        """Regroupe le queryset (déjà filtré par la sidebar admin) par
        (employé, jour), comme l'affichage 'Historique' côté utilisateur —
        avec quelques améliorations : statut 'partiel' réellement calculé
        (pas seulement présent/absent), et prefetch pour éviter le N+1.
        """
        pointages = list(
            queryset.select_related('employe', 'employe__poste', 'site')
            .prefetch_related('scans', 'scans__site')
            .order_by('-date_pointage', 'employe__nom')[:500]
        )

        jours_dict = {}
        for pointage in pointages:
            key = (pointage.employe_id, pointage.date_pointage)
            if key not in jours_dict:
                jours_dict[key] = {
                    'date': pointage.date_pointage, 'employe': pointage.employe, 'site': pointage.site,
                    'matin': None, 'apres_midi': None, 'nuit': None,
                }
            jours_dict[key][pointage.periode] = pointage

        jours_list = []
        for jour in jours_dict.values():
            heures_total = timedelta()
            retard_total = timedelta()
            segments_attendus = 0
            segments_complets = 0
            for cle in ('matin', 'apres_midi'):
                p = jour[cle]
                if p:
                    segments_attendus += 1
                    heures_total += p.heures_travaillees or timedelta()
                    retard_total += p.retard or timedelta()
                    if p.heure_arrivee and p.heure_depart:
                        segments_complets += 1
            if jour['nuit']:
                heures_total += jour['nuit'].heures_travaillees or timedelta()

            if jour['nuit']:
                statut_global = 'present' if (jour['nuit'].heure_arrivee and jour['nuit'].heure_depart) else 'partiel'
            elif segments_attendus == 0:
                statut_global = 'absent'
            elif segments_complets == segments_attendus:
                statut_global = 'present'
            else:
                statut_global = 'partiel'

            jour['heures_total']  = heures_total
            jour['retard_total']  = retard_total
            jour['heures_sup']    = sum((p.get_heures_supplementaires() for p in (jour['matin'], jour['apres_midi'], jour['nuit']) if p), timedelta())
            jour['statut_global'] = statut_global
            jour['is_garde']      = bool(jour['nuit'] and jour['nuit'].type_journee == 'garde')
            jour['multisite']     = bool(
                jour['matin'] and jour['apres_midi'] and jour['matin'].site_id != jour['apres_midi'].site_id
            )
            # ID du Pointage à utiliser pour le lien "Voir dans l'admin"
            ref = jour['nuit'] or jour['matin'] or jour['apres_midi']
            jour['admin_pointage_id'] = ref.id if ref else None
            jours_list.append(jour)

        jours_list.sort(key=lambda j: (j['date'], j['employe'].nom), reverse=True)

        paginator = Paginator(jours_list, 12)
        try:
            page_number = int(cards_page_value or 1)
        except (TypeError, ValueError):
            page_number = 1
        try:
            jours_page = paginator.page(page_number)
        except (EmptyPage, PageNotAnInteger):
            jours_page = paginator.page(1)
        return jours_page
    
    # ============================================================
    # EXPORT EXCEL
    # ============================================================
    
    def export_excel(self, request, queryset):
        """Export Excel au même format que l'interface utilisateur"""
        if not queryset.exists():
            messages.warning(request, "Aucun pointage à exporter.")
            return HttpResponseRedirect(request.META.get('HTTP_REFERER', '/admin/pointage/pointage/'))
        
        dates = queryset.values_list('date_pointage', flat=True).distinct().order_by('date_pointage')
        if not dates:
            messages.warning(request, "Aucune date trouvée.")
            return HttpResponseRedirect(request.META.get('HTTP_REFERER', '/admin/pointage/pointage/'))
        
        date_debut = dates[0]
        date_fin = dates.last()
        
        emp_data = defaultdict(lambda: defaultdict(lambda: {'matin': None, 'apres_midi': None, 'nuit': None}))
        emp_info = {}
        
        for p in queryset:
            emp_info[p.employe.id] = (p.employe.id, p.employe.get_nom_complet(), p.employe.matricule)
            emp_data[p.employe.id][p.date_pointage][p.periode] = p
        
        def work_days(d1, d2):
            days, d = [], d1
            while d <= d2:
                days.append(d)
                d += timedelta(days=1)
            return days
        
        days = work_days(date_debut, date_fin)
        JOURS_FR = ['Lundi', 'Mardi', 'Mercredi', 'Jeudi', 'Vendredi', 'Samedi', 'Dimanche']
        
        def fmt_duree(pointage):
            if not pointage or not pointage.heures_travaillees:
                return '—'
            return pointage.get_duree_formatee()
        
        def fmt_time(t):
            return t.strftime('%H:%M') if t else '—'
        
        BLUE = '1E3A5F'
        BLUE_LIGHT = 'D6E4F0'
        ORANGE_BG = 'FEF3C7'
        ORANGE_FG = 'D97706'
        GREEN_BG = 'DCFCE7'
        GREEN_FG = '15803D'
        RED_BG = 'FEE2E2'
        RED_FG = 'B91C1C'
        PURPLE_BG = 'EDE9FE'
        PURPLE_FG = '7C3AED'
        PURPLE_MED = '4C1D95'
        NIGHT_BG = '1E1B4B'
        NIGHT_MID = '2D1F4E'
        NIGHT_FG = 'A5B4FC'
        DARK = '1A1A1A'
        GREY_LIGHT = 'F5F5F7'
        GREY_MID = 'E5E5E5'
        WHITE = 'FFFFFF'
        TOTAL_BG = 'EEF2FF'
        
        def sd(color=GREY_MID, style='thin'):
            return Side(style=style, color=color)
        
        def b_all(color=GREY_MID):
            s = sd(color)
            return Border(left=s, right=s, top=s, bottom=s)
        
        def b_outer(color=BLUE):
            s = Side(style='medium', color=color)
            return Border(left=s, right=s, top=s, bottom=s)
        
        def b_bottom(color=BLUE):
            return Border(left=sd(), right=sd(), top=sd(),
                          bottom=Side(style='medium', color=color))
        
        def sc(c, value='', bg=WHITE, fg=DARK, bold=False, size=9,
               halign='center', valign='center', wrap=False, border=None, italic=False):
            c.value = excel_safe(value)
            c.font = Font(name='Arial', bold=bold, color=fg, size=size, italic=italic)
            c.fill = PatternFill('solid', start_color=bg)
            c.alignment = Alignment(horizontal=halign, vertical=valign, wrap_text=wrap)
            if border:
                c.border = border
        
        wb = Workbook()
        ws = wb.active
        ws.title = "Résumé Pointages"
        ws.sheet_view.showGridLines = False
        ws.page_setup.orientation = 'landscape'
        ws.page_setup.fitToPage = True
        ws.page_setup.fitToWidth = 1
        
        COL_EMP = 1
        COL_DAYS = 2
        COL_TOTAL = COL_DAYS + len(days)
        
        ws.column_dimensions[get_column_letter(COL_EMP)].width = 15
        for i in range(len(days)):
            ws.column_dimensions[get_column_letter(COL_DAYS + i)].width = 14
        ws.column_dimensions[get_column_letter(COL_TOTAL)].width = 18
        
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=COL_TOTAL)
        sc(ws['A1'],
           value=f"RÉSUMÉ DES POINTAGES  ·  Du {date_debut.strftime('%d/%m/%Y')} au {date_fin.strftime('%d/%m/%Y')}",
           bg=BLUE, fg=WHITE, bold=True, size=13)
        ws.row_dimensions[1].height = 36
        
        HEADER_ROW = 2
        sc(ws.cell(row=HEADER_ROW, column=COL_EMP), value='Employé',
           bg=BLUE, fg=WHITE, bold=True, size=9, border=b_all(BLUE))
        for i, d in enumerate(days):
            label = f"{JOURS_FR[d.weekday()]}\n{d.strftime('%d/%m/%Y')}"
            sc(ws.cell(row=HEADER_ROW, column=COL_DAYS + i), value=label,
               bg=BLUE, fg=WHITE, bold=True, size=8, wrap=True, border=b_all(BLUE))
        sc(ws.cell(row=HEADER_ROW, column=COL_TOTAL), value='TOTAL',
           bg=DARK, fg=WHITE, bold=True, size=10, border=b_all(DARK))
        ws.row_dimensions[HEADER_ROW].height = 28
        
        ROWS_PER_EMP = 8
        SUB_H = [8, 14, 18, 14, 18, 16, 16, 6]
        START_ROW = 3
        
        for emp_idx, (emp_id, day_map) in enumerate(emp_data.items()):
            base = START_ROW + emp_idx * ROWS_PER_EMP
            _, nom_complet, matricule = emp_info[emp_id]
            
            for i, h in enumerate(SUB_H):
                ws.row_dimensions[base + i].height = h
            
            ws.merge_cells(start_row=base, start_column=COL_EMP,
                           end_row=base + 6, end_column=COL_EMP)
            sc(ws.cell(row=base, column=COL_EMP),
               value=f"{nom_complet}\n{matricule}",
               bg=GREY_LIGHT, fg=DARK, bold=True, size=9,
               wrap=True, halign='center', valign='center', border=b_outer())
            ws.cell(row=base + 7, column=COL_EMP).fill = PatternFill('solid', start_color=GREY_MID)
            ws.cell(row=base + 7, column=COL_EMP).border = b_bottom()
            
            tot_retard = timedelta()
            tot_trav = timedelta()
            tot_sup = timedelta()
            tot_gardes = 0
            
            for i, d in enumerate(days):
                col = COL_DAYS + i
                pt_map = day_map.get(d, {})
                matin = pt_map.get('matin')
                apm = pt_map.get('apres_midi')
                nuit = pt_map.get('nuit')
                bg_day = WHITE if i % 2 == 0 else 'FAFAFA'
                
                if nuit and nuit.type_journee == 'garde':
                    tot_gardes += 1
                    h_garde = nuit.heures_travaillees or timedelta()
                    tot_trav += h_garde
                    # Une garde sur un jour férié produit aussi des heures sup.
                    tot_sup += heures_sup_payables(nuit)
                    terminee = bool(nuit.heure_depart)
                    
                    sc(ws.cell(row=base, column=col), bg=NIGHT_MID,
                       border=Border(top=Side(style='medium', color=PURPLE_FG),
                                     left=sd(), right=sd()))
                    ws.merge_cells(start_row=base + 1, start_column=col,
                                   end_row=base + 2, end_column=col)
                    sc(ws.cell(row=base + 1, column=col),
                       value='🌙 Garde de nuit',
                       bg=PURPLE_BG, fg=PURPLE_FG, bold=True, size=9,
                       wrap=True, halign='center', valign='center',
                       border=b_all(PURPLE_FG))
                    sc(ws.cell(row=base + 3, column=col),
                       value='Début  →  Fin',
                       bg=NIGHT_MID, fg=NIGHT_FG, bold=True, size=8,
                       border=b_all(PURPLE_MED))
                    arr_g = fmt_time(nuit.heure_arrivee)
                    dep_g = fmt_time(nuit.heure_depart)
                    sc(ws.cell(row=base + 4, column=col),
                       value=f"{arr_g}  →  {dep_g}",
                       bg=NIGHT_BG, fg=WHITE, bold=True, size=9,
                       border=b_all(PURPLE_MED))
                    sc(ws.cell(row=base + 5, column=col),
                       value=f"Durée : {fmt_duree(nuit)}",
                       bg=PURPLE_BG, fg=PURPLE_FG, bold=True, size=8,
                       border=b_all(PURPLE_FG))
                    if terminee:
                        sc(ws.cell(row=base + 6, column=col),
                           value='✓ Terminée', bg=GREEN_BG, fg=GREEN_FG,
                           bold=True, size=8, border=b_all())
                    else:
                        sc(ws.cell(row=base + 6, column=col),
                           value='⏳ En cours', bg=ORANGE_BG, fg=ORANGE_FG,
                           bold=True, size=8, border=b_all())
                    sc(ws.cell(row=base + 7, column=col), bg=GREY_LIGHT,
                       border=Border(bottom=Side(style='medium', color=PURPLE_FG),
                                     left=sd(), right=sd()))
                else:
                    has_data = matin or apm
                    h_trav = timedelta()
                    h_ret = timedelta()
                    if matin:
                        h_trav += matin.heures_travaillees or timedelta()
                        h_ret += matin.retard or timedelta()
                    if apm:
                        h_trav += apm.heures_travaillees or timedelta()
                        h_ret += apm.retard or timedelta()
                    h_sup = heures_sup_payables(matin, apm)
                    
                    tot_trav += h_trav
                    tot_retard += h_ret
                    tot_sup += h_sup
                    
                    sc(ws.cell(row=base, column=col),
                       bg=bg_day if has_data else GREY_LIGHT,
                       border=Border(top=Side(style='medium', color=BLUE),
                                     left=sd(), right=sd()))
                    sc(ws.cell(row=base + 1, column=col),
                       value='Matin', bg=ORANGE_BG, fg=ORANGE_FG,
                       bold=True, size=8, border=b_all())
                    arr_m = fmt_time(matin.heure_arrivee if matin else None)
                    dep_m = fmt_time(matin.heure_depart if matin else None)
                    sc(ws.cell(row=base + 2, column=col),
                       value=f"{arr_m}  →  {dep_m}" if has_data else '—',
                       bg=bg_day, fg=DARK, bold=True, size=9, border=b_all())
                    sc(ws.cell(row=base + 3, column=col),
                       value='Après-midi', bg=BLUE_LIGHT, fg=BLUE,
                       bold=True, size=8, border=b_all())
                    arr_s = fmt_time(apm.heure_arrivee if apm else None)
                    dep_s = fmt_time(apm.heure_depart if apm else None)
                    sc(ws.cell(row=base + 4, column=col),
                       value=f"{arr_s}  →  {dep_s}" if has_data else '—',
                       bg=bg_day, fg=DARK, bold=True, size=9, border=b_all())
                    sc(ws.cell(row=base + 5, column=col),
                       value=f"Retard : {int(h_ret.total_seconds() // 60)}min" if h_ret.total_seconds() > 0 else '—',
                       bg=RED_BG if h_ret.total_seconds() > 0 else bg_day,
                       fg=RED_FG if h_ret.total_seconds() > 0 else '999999',
                       size=8, italic=True, border=b_all())
                    sc(ws.cell(row=base + 6, column=col),
                       value=f"H.sup : {fmt_duree(Pointage(heures_travaillees=h_sup))}" if h_sup.total_seconds() > 0 else '—',
                       bg=GREEN_BG if h_sup.total_seconds() > 0 else bg_day,
                       fg=GREEN_FG if h_sup.total_seconds() > 0 else '999999',
                       size=8, italic=True, border=b_all())
                    sc(ws.cell(row=base + 7, column=col), bg=GREY_LIGHT,
                       border=Border(bottom=Side(style='medium', color=BLUE),
                                     left=sd(), right=sd()))
            
            ws.merge_cells(start_row=base, start_column=COL_TOTAL,
                           end_row=base + 6, end_column=COL_TOTAL)
            
            total_lines = [
                f"Retards :\n{Pointage(heures_travaillees=tot_retard).get_duree_formatee()}" if tot_retard.total_seconds() > 0 else "Retards :\n0h00",
                f"\nH. Travaillées :\n{Pointage(heures_travaillees=tot_trav).get_duree_formatee()}",
                f"\nH. Supp :\n{Pointage(heures_travaillees=tot_sup).get_duree_formatee()}" if tot_sup.total_seconds() > 0 else "\nH. Supp :\n0h00",
            ]
            if tot_gardes > 0:
                total_lines.append(f"\nGardes :\n{tot_gardes}")
            
            sc(ws.cell(row=base, column=COL_TOTAL),
               value="\n".join(total_lines),
               bg=TOTAL_BG, fg=DARK, size=9,
               wrap=True, halign='center', valign='center',
               border=b_outer(BLUE))
            ws.cell(row=base + 7, column=COL_TOTAL).fill = PatternFill('solid', start_color=GREY_MID)
            ws.cell(row=base + 7, column=COL_TOTAL).border = b_bottom()
        
        ws.freeze_panes = f'{get_column_letter(COL_DAYS)}{HEADER_ROW + 1}'
        
        filename = f"resume_pointages_{date_debut.strftime('%Y%m%d')}_{date_fin.strftime('%Y%m%d')}.xlsx"
        response = HttpResponse(
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        wb.save(response)
        return response


# ============================================================
# DEMANDE DE MODIFICATION
# ============================================================

@admin.register(DemandeModification)
class DemandeModificationAdmin(admin.ModelAdmin):
    list_display = ('demandeur', 'type_action', 'cible', 'statut_badge', 'date_creation', 'boutons_action')
    list_filter = ('statut', 'type_action', 'cible')
    search_fields = ('demandeur__username',)
    actions = ['approuver_demandes', 'refuser_demandes']

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('demandeur', 'traitee_par')

    readonly_fields = (
        'demandeur', 'type_action', 'cible',
        'donnees_formatees', 'statut_badge',
        'date_creation', 'traitee_par', 'date_traitement',
        'boutons_fiche',
    )

    fieldsets = (
        ('Informations', {
            'fields': ('demandeur', 'type_action', 'cible', 'date_creation')
        }),
        ('Données soumises', {
            'fields': ('donnees_formatees',)
        }),
        ('Statut', {
            'fields': ('statut_badge', 'traitee_par', 'date_traitement')
        }),
        ('Commentaire', {
            'fields': ('commentaire',)
        }),
    )

    def has_add_permission(self, request):
        return False

    def statut_badge(self, obj):
        styles = {
            'en_attente': ('rgba(251,191,36,.12)', '#fbbf24', '⏳ En attente'),
            'approuvee': ('rgba(74,222,128,.12)', '#4ade80', '✅ Approuvée'),
            'refusee': ('rgba(248,113,113,.12)', '#f87171', '❌ Refusée'),
        }
        bg, color, label = styles.get(obj.statut, ('rgba(255,255,255,.07)', '#e8eaf0', obj.statut))
        return mark_safe(
            f'<span style="background:{bg};color:{color};padding:4px 12px;'
            f'border-radius:20px;font-size:12px;font-weight:600;white-space:nowrap;">'
            f'{label}</span>'
        )
    statut_badge.short_description = 'Statut'

    def boutons_action(self, obj):
        if obj.statut != 'en_attente':
            return mark_safe(
                '<span style="color:rgba(232,234,240,.3);font-size:12px;font-style:italic;">Traitée</span>'
            )
        url_approuver = reverse('admin:demande_approuver', args=[obj.pk])
        url_refuser = reverse('admin:demande_refuser', args=[obj.pk])
        return mark_safe(
            f'<div style="display:flex;gap:6px;">'
            f'<a href="{url_approuver}" style="background:rgba(74,222,128,.12);color:#4ade80;'
            f'border:1px solid rgba(74,222,128,.3);padding:4px 12px;border-radius:6px;'
            f'font-size:11px;font-weight:600;text-decoration:none;white-space:nowrap;">✅ Accepter</a>'
            f'<a href="{url_refuser}" style="background:rgba(248,113,113,.12);color:#f87171;'
            f'border:1px solid rgba(248,113,113,.3);padding:4px 12px;border-radius:6px;'
            f'font-size:11px;font-weight:600;text-decoration:none;white-space:nowrap;">❌ Refuser</a>'
            f'</div>'
        )
    boutons_action.short_description = 'Actions'

    def boutons_fiche(self, obj):
        btn_retour = (
            '<a href="../" style="display:inline-flex;align-items:center;gap:6px;'
            'background:rgba(255,255,255,.06);color:#e8eaf0;'
            'border:1px solid rgba(255,255,255,.15);padding:8px 18px;'
            'border-radius:6px;font-size:13px;font-weight:600;text-decoration:none;">'
            '← Retour</a>'
        )
        if obj.statut != 'en_attente':
            return mark_safe(btn_retour)

        return mark_safe(
            '<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">'
            '<button type="submit" name="_accepter" value="1" '
            'style="background:rgba(74,222,128,.15);color:#4ade80;'
            'border:1px solid rgba(74,222,128,.35);padding:8px 20px;'
            'border-radius:6px;font-size:13px;font-weight:600;cursor:pointer;">'
            '✅ Accepter</button>'
            '<button type="submit" name="_refuser" value="1" '
            'style="background:rgba(248,113,113,.15);color:#f87171;'
            'border:1px solid rgba(248,113,113,.35);padding:8px 20px;'
            'border-radius:6px;font-size:13px;font-weight:600;cursor:pointer;">'
            '❌ Refuser</button>'
            + btn_retour +
            '</div>'
        )
    boutons_fiche.short_description = ''

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path('<int:pk>/approuver/', self.admin_site.admin_view(self.approuver_view), name='demande_approuver'),
            path('<int:pk>/refuser/', self.admin_site.admin_view(self.refuser_view), name='demande_refuser'),
        ]
        return custom + urls

    def approuver_view(self, request, pk):
        # Corrigé le 15/09/2026 : ce lien était accessible en GET direct
        # depuis la liste (bouton "✅ Accepter"), sans confirmation — un
        # clic accidentel en parcourant la liste appliquait immédiatement
        # une modification réelle (création/modification/suppression),
        # sans recours. De plus, une action qui modifie des données ne
        # devrait jamais s'exécuter sur un simple GET (pas de protection
        # CSRF sur un lien). Le GET affiche maintenant une page de
        # confirmation ; seul le POST (avec jeton CSRF) applique réellement
        # la demande — même principe que le bouton "Accepter" déjà présent
        # sur la fiche détail (boutons_fiche/response_change), qui lui
        # passait déjà correctement par un formulaire POST.
        demande = get_object_or_404(DemandeModification, pk=pk)
        if demande.statut != 'en_attente':
            self.message_user(request, f"Demande #{pk} déjà traitée.", level='warning')
            return HttpResponseRedirect("../../")

        if request.method == 'POST':
            try:
                self._appliquer_demande(demande)
                demande.statut = 'approuvee'
                demande.traitee_par = request.user
                demande.date_traitement = timezone.now()
                demande.save()
                self.message_user(request, f"✅ Demande #{pk} approuvée et appliquée.")
            except Exception as e:
                self.message_user(request, f"❌ Erreur : {e}", level='error')
            return HttpResponseRedirect("../../")

        return render(request, 'admin/pointage/demandemodification/confirm_action.html', {
            'demande': demande, 'action': 'approuver',
            'titre': "Approuver cette demande ?",
            'texte': "La modification sera appliquée immédiatement et ne pourra pas être annulée automatiquement.",
            'label_bouton': "✅ Confirmer l'approbation",
            'couleur': '#16a34a',
            'donnees_html': self.donnees_formatees(demande),
            'opts': self.model._meta,
        })

    def refuser_view(self, request, pk):
        # Même correction que approuver_view ci-dessus.
        demande = get_object_or_404(DemandeModification, pk=pk)
        if demande.statut != 'en_attente':
            self.message_user(request, f"Demande #{pk} déjà traitée.", level='warning')
            return HttpResponseRedirect("../../")

        if request.method == 'POST':
            demande.statut = 'refusee'
            demande.traitee_par = request.user
            demande.date_traitement = timezone.now()
            demande.save()
            self.message_user(request, f"❌ Demande #{pk} refusée.")
            return HttpResponseRedirect("../../")

        return render(request, 'admin/pointage/demandemodification/confirm_action.html', {
            'demande': demande, 'action': 'refuser',
            'titre': "Refuser cette demande ?",
            'texte': "L'employé devra soumettre une nouvelle demande s'il souhaite la reformuler.",
            'label_bouton': "❌ Confirmer le refus",
            'couleur': '#dc2626',
            'donnees_html': self.donnees_formatees(demande),
            'opts': self.model._meta,
        })

    def response_change(self, request, obj):
        if '_accepter' in request.POST and obj.statut == 'en_attente':
            if self._approuver_atomiquement(request, obj):
                self.message_user(request, f"✅ Demande #{obj.pk} approuvée et appliquée.")
            return HttpResponseRedirect("../")

        if '_refuser' in request.POST and obj.statut == 'en_attente':
            obj.statut = 'refusee'
            obj.traitee_par = request.user
            obj.date_traitement = timezone.now()
            obj.save()
            self.message_user(request, f"❌ Demande #{obj.pk} refusée.")
            return HttpResponseRedirect("../")

        return super().response_change(request, obj)

    def save_model(self, request, obj, form, change):
        if change:
            original = DemandeModification.objects.get(pk=obj.pk)
            obj.demandeur = original.demandeur
            obj.type_action = original.type_action
            obj.cible = original.cible
            obj.cible_id = original.cible_id
            obj.donnees = original.donnees
            obj.statut = original.statut
            obj.traitee_par = original.traitee_par
            obj.date_traitement = original.date_traitement
        super().save_model(request, obj, form, change)

    _CIBLE_MODELE = {'employe': Employe, 'site': Site, 'poste': Poste}

    def _label_champ(self, modele, champ):
        """Libellé humain d'un champ, tiré du modèle réel (verbose_name) —
        se met à jour tout seul si le modèle change, jamais codé en dur."""
        try:
            return modele._meta.get_field(champ).verbose_name.capitalize()
        except Exception:
            return champ.replace('_', ' ').capitalize()

    def _valeur_affichable(self, champ, valeur):
        """Résout les valeurs de clé étrangère (ex: poste=3) vers un
        libellé lisible (ex: 'Infirmier') plutôt qu'un ID brut."""
        if valeur is None or valeur == '':
            return mark_safe('<span style="color:rgba(255,255,255,.35);font-style:italic;">vide</span>')
        if champ == 'poste':
            poste = Poste.objects.filter(pk=valeur).first()
            return poste.nom if poste else f"#{valeur} (introuvable)"
        return str(valeur)

    def donnees_formatees(self, obj):
        if not obj.donnees and obj.type_action != 'delete':
            return '—'

        modele = self._CIBLE_MODELE.get(obj.cible)
        cible_actuelle = None
        if modele and obj.cible_id and obj.type_action in ('update', 'delete'):
            cible_actuelle = modele.objects.filter(pk=obj.cible_id).first()

        entete_cible = ''
        if obj.type_action != 'create':
            if cible_actuelle is not None:
                entete_cible = format_html(
                    '<div style="padding:8px 14px;background:rgba(79,142,247,.08);'
                    'border-radius:6px;margin-bottom:10px;font-size:12px;color:#e8eaf0;">'
                    'Concerne : <strong>{}</strong></div>',
                    str(cible_actuelle)
                )
            else:
                entete_cible = mark_safe(
                    '<div style="padding:8px 14px;background:rgba(248,113,113,.1);'
                    'border-radius:6px;margin-bottom:10px;font-size:12px;color:#f87171;">'
                    "⚠️ L'élément visé n'existe plus (déjà supprimé ou modifié depuis)</div>"
                )

        if obj.type_action == 'delete':
            if not cible_actuelle:
                return mark_safe(entete_cible or '—')
            lignes = []
            for champ in modele._meta.fields:
                if champ.name in ('id',):
                    continue
                lignes.append(format_html(
                    '<tr><td style="padding:8px 14px;color:rgba(255,255,255,.45);font-size:11px;'
                    'text-transform:uppercase;letter-spacing:.08em;white-space:nowrap;'
                    'border-bottom:1px solid rgba(255,255,255,.06)">{}</td>'
                    '<td style="padding:8px 14px;font-weight:500;color:#e8eaf0;'
                    'border-bottom:1px solid rgba(255,255,255,.06)">{}</td></tr>',
                    self._label_champ(modele, champ.name),
                    str(getattr(cible_actuelle, champ.name))
                ))
            return format_html(
                '{}<table style="border-collapse:collapse;width:100%;background:#1c2236;'
                'border-radius:8px;overflow:hidden;border:1px solid rgba(255,255,255,.07)">'
                '<tr><td colspan="2" style="padding:8px 14px;font-size:11px;color:#f87171;'
                'text-transform:uppercase;letter-spacing:.08em;">🗑️ Élément qui sera supprimé</td></tr>{}</table>',
                mark_safe(entete_cible), mark_safe(''.join(lignes))
            )

        lignes = []
        for champ, nouvelle_valeur in obj.donnees.items():
            label = self._label_champ(modele, champ) if modele else champ.replace('_', ' ').capitalize()
            nouvelle_affichee = self._valeur_affichable(champ, nouvelle_valeur)

            if obj.type_action == 'update' and cible_actuelle is not None:
                ancienne_brute = getattr(cible_actuelle, f"{champ}_id", None)
                if ancienne_brute is None and not hasattr(cible_actuelle, f"{champ}_id"):
                    ancienne_brute = getattr(cible_actuelle, champ, None)
                ancienne_affichee = self._valeur_affichable(champ, ancienne_brute)
                a_change = str(ancienne_brute) != str(nouvelle_valeur)

                lignes.append(format_html(
                    '<tr style="{}">'
                    '<td style="padding:8px 14px;color:rgba(255,255,255,.45);font-size:11px;'
                    'text-transform:uppercase;letter-spacing:.08em;white-space:nowrap;'
                    'border-bottom:1px solid rgba(255,255,255,.06)">{}</td>'
                    '<td style="padding:8px 14px;color:{};border-bottom:1px solid rgba(255,255,255,.06)">{}</td>'
                    '<td style="padding:8px 14px;text-align:center;color:rgba(255,255,255,.3);'
                    'border-bottom:1px solid rgba(255,255,255,.06)">→</td>'
                    '<td style="padding:8px 14px;font-weight:600;color:{};'
                    'border-bottom:1px solid rgba(255,255,255,.06)">{}</td></tr>',
                    'background:rgba(74,222,128,.05);' if a_change else '',
                    label,
                    'rgba(255,255,255,.35);text-decoration:line-through;' if a_change else '#e8eaf0;',
                    ancienne_affichee,
                    '#4ade80;' if a_change else '#e8eaf0;',
                    nouvelle_affichee,
                ))
            else:
                # Création (pas de "avant" — l'élément n'existe pas encore)
                lignes.append(format_html(
                    '<tr>'
                    '<td style="padding:8px 14px;color:rgba(255,255,255,.45);font-size:11px;'
                    'text-transform:uppercase;letter-spacing:.08em;white-space:nowrap;'
                    'border-bottom:1px solid rgba(255,255,255,.06)">{}</td>'
                    '<td colspan="3" style="padding:8px 14px;font-weight:500;color:#e8eaf0;'
                    'border-bottom:1px solid rgba(255,255,255,.06)">{}</td></tr>',
                    label, nouvelle_affichee
                ))

        entete_colonnes = '' if obj.type_action == 'create' else (
            '<tr><td></td><td style="padding:4px 14px;font-size:10px;color:rgba(255,255,255,.35);'
            'text-transform:uppercase;">Avant</td><td></td>'
            '<td style="padding:4px 14px;font-size:10px;color:rgba(255,255,255,.35);'
            'text-transform:uppercase;">Après</td></tr>'
        )
        return format_html(
            '{}<table style="border-collapse:collapse;width:100%;background:#1c2236;'
            'border-radius:8px;overflow:hidden;border:1px solid rgba(255,255,255,.07)">{}{}</table>',
            mark_safe(entete_cible), mark_safe(entete_colonnes), mark_safe(''.join(lignes))
        )
    donnees_formatees.short_description = "Détails de la demande"

    @admin.action(description="✅ Approuver les demandes sélectionnées")
    def approuver_demandes(self, request, queryset):
        reussies = sum(
            1 for demande in queryset.filter(statut='en_attente')
            if self._approuver_atomiquement(request, demande)
        )
        if reussies:
            self.message_user(request, f"✅ {reussies} demande(s) approuvée(s) et appliquée(s).")

    def _approuver_atomiquement(self, request, demande):
        """Applique la demande et la marque approuvée dans UNE transaction.

        Avant, une application à moitié faite restait enregistrée si une
        étape échouait, et la demande restait « en attente » : un second
        clic appliquait la modification une deuxième fois.
        """
        try:
            with transaction.atomic():
                verrou = DemandeModification.objects.select_for_update().get(pk=demande.pk)
                if verrou.statut != 'en_attente':
                    self.message_user(request, f"Demande #{demande.pk} déjà traitée.", level='warning')
                    return False
                self._appliquer_demande(verrou)
                verrou.statut = 'approuvee'
                verrou.traitee_par = request.user
                verrou.date_traitement = timezone.now()
                verrou.save()
            return True
        except Exception:
            logger.exception("Application de la demande %s impossible", demande.pk)
            self.message_user(
                request,
                f"❌ Demande #{demande.pk} : l'application a échoué, rien n'a été modifié.",
                level='error',
            )
            return False

    @admin.action(description="❌ Refuser les demandes sélectionnées")
    def refuser_demandes(self, request, queryset):
        for demande in queryset.filter(statut='en_attente'):
            demande.statut = 'refusee'
            demande.traitee_par = request.user
            demande.date_traitement = timezone.now()
            demande.save()
        self.message_user(request, "❌ Demandes refusées.")

    def _appliquer_demande(self, demande):
        d = demande.donnees

        if demande.cible == 'employe':
            if demande.type_action == 'create':
                Employe.objects.create(
                    nom=d['nom'], prenom=d['prenom'],
                    matricule=d['matricule'],
                    poste_id=d.get('poste'),
                    actif=d.get('actif', True)
                )
            elif demande.type_action == 'update':
                Employe.objects.filter(pk=demande.cible_id).update(
                    nom=d['nom'], prenom=d['prenom'],
                    matricule=d['matricule'],
                    poste_id=d.get('poste'),
                    actif=d.get('actif', True)
                )
            elif demande.type_action == 'delete':
                try:
                    employe = Employe.objects.get(pk=demande.cible_id)
                    employe.delete()
                except Employe.DoesNotExist:
                    pass

        elif demande.cible == 'site':
            if demande.type_action == 'create':
                Site.objects.create(
                    nom=d['nom'], adresse=d.get('adresse', ''),
                    heure_ouverture_matin=d['heure_ouverture_matin'],
                    heure_fermeture_matin=d['heure_fermeture_matin'],
                    heure_ouverture_apres_midi=d['heure_ouverture_apres_midi'],
                    heure_fermeture_apres_midi=d['heure_fermeture_apres_midi'],
                )
            elif demande.type_action == 'update':
                Site.objects.filter(pk=demande.cible_id).update(
                    nom=d['nom'], adresse=d.get('adresse', ''),
                    heure_ouverture_matin=d['heure_ouverture_matin'],
                    heure_fermeture_matin=d['heure_fermeture_matin'],
                    heure_ouverture_apres_midi=d['heure_ouverture_apres_midi'],
                    heure_fermeture_apres_midi=d['heure_fermeture_apres_midi'],
                )
            elif demande.type_action == 'delete':
                Site.objects.filter(pk=demande.cible_id).delete()

        elif demande.cible == 'poste':
            if demande.type_action == 'create':
                Poste.objects.create(
                    nom=d['nom'],
                    description=d.get('description', ''),
                    couleur=d.get('couleur', '#4361ee')
                )
            elif demande.type_action == 'update':
                Poste.objects.filter(pk=demande.cible_id).update(
                    nom=d['nom'],
                    description=d.get('description', ''),
                    couleur=d.get('couleur', '#4361ee')
                )
            elif demande.type_action == 'delete':
                Poste.objects.filter(pk=demande.cible_id).delete()


# ============================================================
# SCAN
# ============================================================

@admin.register(Scan)
class ScanAdmin(admin.ModelAdmin):
    list_display = ('employe', 'site', 'timestamp_local', 'type_scan_display')
    list_filter = ('type_scan', 'site', 'timestamp')
    search_fields = ('employe__nom', 'employe__prenom', 'employe__matricule')
    readonly_fields = ('timestamp',)
    date_hierarchy = 'timestamp'

    def get_queryset(self, request):
        # Scan est probablement la table la PLUS volumineuse du projet
        # (un scan par tentative, y compris refusées) — sans ça, la liste
        # de 100 lignes déclenchait jusqu'à 200 requêtes SQL supplémentaires.
        return super().get_queryset(request).select_related('employe', 'site')

    def timestamp_local(self, obj):
        return obj.get_timestamp_local().strftime('%d/%m/%Y %H:%M:%S')
    timestamp_local.short_description = 'Heure locale'

    def type_scan_display(self, obj):
        colors = {
            'entree_matin': '#4f8ef7',
            'sortie_matin': '#4ade80',
            'entree_apres_midi': '#fbbf24',
            'sortie_apres_midi': '#22d3ee',
            'debut_garde': '#a78bfa',
            'fin_garde': '#94a3b8',
        }
        color = colors.get(obj.type_scan, '#94a3b8')
        return mark_safe(
            f'<span style="background:rgba(255,255,255,.07);color:{color};'
            f'padding:3px 10px;border-radius:20px;font-size:11px;font-weight:600;'
            f'letter-spacing:.05em;border:1px solid {color}40">'
            f'{obj.get_type_scan_display()}</span>'
        )
    type_scan_display.short_description = 'Type de scan'


# ============================================================
# ANOMALIES DE POINTAGE
# ============================================================

class AnomalieTraitementInline(admin.StackedInline):
    model = AnomalieTraitement
    can_delete = False
    extra = 0
    max_num = 1
    fields = ('administrateur', 'date_traitement', 'commentaire', 'pointage_concerne', 'corrections')
    readonly_fields = ('administrateur', 'date_traitement', 'commentaire', 'pointage_concerne', 'corrections')


@admin.register(AnomaliePointage)
class AnomaliePointageAdmin(admin.ModelAdmin):
    list_display = ('type_display', 'employe_ou_matricule', 'gravite_badge', 'statut_badge', 'created_at', 'boutons_action')
    list_filter = ('statut', 'type')
    search_fields = ('employe__nom', 'employe__prenom', 'employe__matricule', 'matricule_scanne', 'message')
    date_hierarchy = 'created_at'
    inlines = [AnomalieTraitementInline]
    actions = ['marquer_traitees', 'marquer_cloturees']
    ordering = ('-created_at',)

    def get_queryset(self, request):
        # Même raison que PointageAdmin.get_queryset : 'employe', 'site' et
        # 'cloturee_par' sont affichés/utilisés sur chaque ligne.
        return super().get_queryset(request).select_related('employe', 'site', 'cloturee_par')

    readonly_fields = (
        'type', 'employe', 'matricule_scanne', 'site',
        'message', 'contexte_formate', 'gravite_badge', 'statut_badge',
        'cloturee_par', 'date_cloture', 'created_at',
    )

    fieldsets = (
        ("Anomalie", {
            'fields': ('type', 'gravite_badge', 'employe', 'matricule_scanne', 'site', 'created_at')
        }),
        ("Détails", {'fields': ('message', 'contexte_formate')}),
        ("Statut", {'fields': ('statut_badge', 'cloturee_par', 'date_cloture')}),
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def type_display(self, obj):
        return obj.get_type_display()
    type_display.short_description = 'Type'

    def employe_ou_matricule(self, obj):
        if obj.employe:
            return obj.employe.get_nom_complet()
        return obj.matricule_scanne or '—'
    employe_ou_matricule.short_description = 'Employé'

    def gravite_badge(self, obj):
        styles = {
            'info': ('rgba(96,165,250,.12)', '#60a5fa', 'ℹ️ Info'),
            'warning': ('rgba(251,191,36,.12)', '#fbbf24', '⚠️ Avertissement'),
            'critique': ('rgba(248,113,113,.12)', '#f87171', '🚨 Critique'),
        }
        bg, color, label = styles.get(obj.gravite, ('rgba(255,255,255,.07)', '#e8eaf0', obj.gravite))
        return mark_safe(
            f'<span style="background:{bg};color:{color};padding:4px 12px;'
            f'border-radius:20px;font-size:12px;font-weight:600;white-space:nowrap;">'
            f'{label}</span>'
        )
    gravite_badge.short_description = 'Gravité'

    def boutons_action(self, obj):
        """Actions RH directement visibles dans la liste Jazzmin."""
        if obj.statut == AnomaliePointage.STATUT_CLOTUREE:
            return mark_safe(
                '<span style="color:#4ade80;font-size:12px;font-style:italic;">'
                '✓ Clôturée</span>'
            )
        url = reverse('admin_anomaly_workflow', args=[obj.pk])
        label = '🔧 Traiter' if obj.statut == AnomaliePointage.STATUT_OUVERTE else '👁️ Voir / traiter'
        return mark_safe(
            f'<a href="{url}" style="display:inline-flex;align-items:center;'
            f'gap:5px;background:rgba(79,142,247,.12);color:#60a5fa;'
            f'border:1px solid rgba(79,142,247,.35);padding:5px 12px;'
            f'border-radius:6px;font-size:11px;font-weight:600;'
            f'text-decoration:none;white-space:nowrap;">{label}</a>'
        )
    boutons_action.short_description = 'Actions'

    def statut_badge(self, obj):
        styles = {
            AnomaliePointage.STATUT_OUVERTE: ('rgba(248,113,113,.12)', '#f87171', '🔴 Ouverte'),
            AnomaliePointage.STATUT_TRAITEE: ('rgba(251,191,36,.12)', '#fbbf24', '🟡 Traitée'),
            AnomaliePointage.STATUT_CLOTUREE: ('rgba(74,222,128,.12)', '#4ade80', '✅ Clôturée'),
        }
        bg, color, label = styles.get(obj.statut, ('rgba(255,255,255,.07)', '#e8eaf0', obj.statut))
        return mark_safe(
            f'<span style="background:{bg};color:{color};padding:4px 12px;'
            f'border-radius:20px;font-size:12px;font-weight:600;white-space:nowrap;">'
            f'{label}</span>'
        )
    statut_badge.short_description = 'Statut'

    def contexte_formate(self, obj):
        if not obj.contexte:
            return '—'
        return format_html(
            '<pre style="background:#1c2236;border:1px solid rgba(255,255,255,.07);'
            'border-radius:8px;padding:12px 14px;font-size:12px;color:#e8eaf0;'
            'white-space:pre-wrap;">{}</pre>',
            json.dumps(obj.contexte, indent=2, ensure_ascii=False, default=str)
        )
    contexte_formate.short_description = "Contexte"

    def lien_traitement(self, obj):
        # Conservé pour compatibilité / usage éventuel ailleurs, mais n'est
        # PLUS affiché comme champ de formulaire (voir capture d'écran
        # utilisateur : ça rendait mal, mélangé aux onglets). Le vrai bouton
        # est maintenant dans le panneau d'actions, à droite — voir
        # templates/admin/pointage/anomaliepointage/change_form.html.
        if not obj or not obj.pk:
            return '—'
        if obj.statut == AnomaliePointage.STATUT_CLOTUREE:
            return mark_safe('<span style="color:#8b93a7;font-size:12px;">Anomalie déjà clôturée — aucun traitement possible.</span>')
        url = reverse('admin:anomalie_corriger_pointage', args=[obj.pk])
        return format_html(
            '<a href="{}" class="button" style="text-decoration:none;background:#4f8ef7;'
            'border-color:#4f8ef7;color:white;">📝 Traiter / corriger le pointage</a>',
            url
        )
    lien_traitement.short_description = 'Action'

    @admin.action(description="✅ Marquer comme traitées")
    def marquer_traitees(self, request, queryset):
        count = 0
        for anomalie in queryset.exclude(statut=AnomaliePointage.STATUT_CLOTUREE):
            try:
                marquer_traitee(
                    anomalie, request.user,
                    type_action=AnomalieTraitement.ACTION_CORRECTION,
                    commentaire="Marquée traitée depuis l'administration.",
                )
                count += 1
            except ValueError as e:
                self.message_user(request, f"❌ Anomalie #{anomalie.pk} : {e}", level=messages.ERROR)
        self.message_user(request, f"✅ {count} anomalie(s) marquée(s) comme traitée(s).")

    @admin.action(description="🔒 Clôturer")
    def marquer_cloturees(self, request, queryset):
        count = 0
        for anomalie in queryset:
            try:
                marquer_cloturee(anomalie, request.user)
                count += 1
            except ValueError as e:
                self.message_user(request, f"❌ Anomalie #{anomalie.pk} : {e}", level=messages.ERROR)
        self.message_user(request, f"🔒 {count} anomalie(s) clôturée(s).")

    # ------------------------------------------------------------
    # Correction réelle du pointage depuis l'admin d'une anomalie.
    # Réutilise PointageForm + marquer_traitee() (déjà existants) —
    # écrit directement le Pointage, ne passe jamais par process_scan()
    # ni par la state machine (c'est une correction manuelle RH, pas
    # un scan).
    # ------------------------------------------------------------
    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                '<int:anomalie_id>/corriger-pointage/',
                self.admin_site.admin_view(self.corriger_pointage_view),
                name='anomalie_corriger_pointage',
            ),
        ]
        return custom + urls

    @transaction.atomic
    def corriger_pointage_view(self, request, anomalie_id):
        anomalie = get_object_or_404(AnomaliePointage.objects.select_for_update(), pk=anomalie_id)

        if anomalie.statut == AnomaliePointage.STATUT_CLOTUREE:
            self.message_user(request, "❌ Cette anomalie est déjà clôturée.", level=messages.ERROR)
            return redirect(f'/admin/pointage/anomaliepointage/{anomalie.pk}/change/')

        if request.method == 'POST':
            commentaire = request.POST.get('commentaire', '').strip()

            try:
                pointage, corrections, created = corriger_pointage_anomalie(
                    anomalie=anomalie,
                    administrateur=request.user,
                    donnees=request.POST,
                    commentaire=commentaire,
                )
                self.message_user(
                    request,
                    f"✅ Pointage {'créé' if created else 'corrigé'}, anomalie #{anomalie.pk} traitée.",
                )
            except ValidationError as e:
                form = PointageForm(request.POST)
                if form.is_valid():
                    self.message_user(request, f"❌ {e}", level=messages.ERROR)
                    return redirect(f'/admin/pointage/anomaliepointage/{anomalie.pk}/change/')
                return render(request, 'admin/pointage/anomalie/corriger_pointage_v2.html', {
                    'anomalie': anomalie,
                    'form': form,
                    'opts': self.model._meta,
                })
            except (ValueError, PermissionError) as e:
                self.message_user(request, f"❌ {e}", level=messages.ERROR)
            except Exception:
                transaction.set_rollback(True)
                self.message_user(
                    request,
                    "❌ Le traitement de la correction a échoué. Aucune modification n'a été enregistrée.",
                    level=messages.ERROR,
                )

            return redirect(f'/admin/pointage/anomaliepointage/{anomalie.pk}/change/')

        # GET : préremplir avec le pointage existant s'il y en a un.
        # Priorité à anomalie.contexte['periode'] quand disponible (ex:
        # départ anticipé) — sinon, .order_by('periode').first() trie
        # alphabétiquement ('apres_midi' < 'matin') et peut présélectionner
        # le MAUVAIS pointage si les deux existent le même jour (bug réel :
        # une anomalie concernant le matin faisait apparaître le pointage
        # après-midi dans le formulaire, risque de corriger/écraser le
        # mauvais enregistrement sans s'en rendre compte).
        initial = {}
        pointage_existant = None
        if anomalie.employe and anomalie.date_pointage:
            periode_anomalie = (anomalie.contexte or {}).get('periode')
            qs = Pointage.objects.filter(
                employe=anomalie.employe, date_pointage=anomalie.date_pointage,
            )
            if periode_anomalie:
                pointage_existant = qs.filter(periode=periode_anomalie).first()
            if not pointage_existant:
                pointage_existant = qs.order_by('periode').first()
        if pointage_existant:
            initial = {
                'employe': pointage_existant.employe_id, 'site': pointage_existant.site_id,
                'date_pointage': pointage_existant.date_pointage, 'periode': pointage_existant.periode,
                'type_journee': pointage_existant.type_journee,
                'heure_arrivee': pointage_existant.heure_arrivee, 'heure_depart': pointage_existant.heure_depart,
                'statut': pointage_existant.statut, 'notes': pointage_existant.notes,
            }
        elif anomalie.employe:
            initial = {'employe': anomalie.employe_id, 'site': anomalie.site_id, 'date_pointage': anomalie.date_pointage}

        form = PointageForm(initial=initial)
        return render(request, 'admin/pointage/anomalie/corriger_pointage_v2.html', {
            'anomalie': anomalie, 'form': form, 'opts': self.model._meta,
        })


# ============================================================
# AUDIT DE POINTAGE — lecture seule pour le RH
# ============================================================
# Le journal PointageAudit est alimenté (voir overtime_admin.py) mais
# n'était jusqu'ici accessible nulle part dans l'admin : les entrées
# existaient en base sans qu'aucun RH ne puisse les consulter.

@admin.register(PointageAudit)
class PointageAuditAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'pointage', 'administrateur', 'action', 'motif')
    list_filter = ('action', 'created_at')
    search_fields = (
        'pointage__employe__nom', 'pointage__employe__prenom',
        'pointage__employe__matricule', 'motif',
    )
    readonly_fields = ('pointage', 'administrateur', 'action', 'avant', 'apres', 'motif', 'created_at')
    date_hierarchy = 'created_at'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('pointage', 'administrateur')

    # Journal immuable : consultation uniquement, aucune création/modification/
    # suppression manuelle depuis l'admin.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


# ============================================================
# CONFIGURATION DU SITE ADMIN
# ============================================================

# "Groupes" (auth.Group, système de permissions Django par groupe) n'est
# utilisé nulle part dans ce projet — les permissions sont gérées via
# CustomUser.is_staff. Le désinscrire retire "Groupes" de la sidebar,
# qui n'affiche alors plus que "Utilisateurs" (déjà enregistré plus haut,
# sous pointage.CustomUser) à cet endroit.
admin.site.unregister(Group)

admin.site.site_header = "Pointage QR — Administration"
admin.site.site_title = "Pointage QR"
admin.site.index_title = "Tableau de bord d'administration"