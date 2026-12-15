# pointage/tests/test_corrections_audit_12_2026.py
#
# Régressions des corrections issues de l'audit du 14/12/2026.
import io
from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from django.core.management import call_command

from pointage.management.commands.recalculer_heures_supplementaires import gel_heures_sup_leve
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from pointage.models import (
    AnomaliePointage, CustomUser, Employe, JourFerie, Pointage, PointageAudit, Site,
)


def _site(nom, fermeture_apm=time(16, 0)):
    return Site.objects.create(
        nom=nom, adresse="A",
        heure_ouverture_matin=time(8, 0), heure_fermeture_matin=time(12, 0),
        heure_ouverture_apres_midi=time(13, 0), heure_fermeture_apres_midi=fermeture_apm,
    )


def _cellules(response):
    wb = load_workbook(io.BytesIO(response.content))
    return [str(c.value) for row in wb.active.iter_rows() for c in row if c.value is not None]


class ExportHeuresSupTests(TestCase):
    """L'export calculait « temps travaillé − 8 h » au lieu des heures sup du modèle."""

    def setUp(self):
        self.admin = CustomUser.objects.create_user(username="rh_export_hs", password="x", role="admin")
        self.client = Client()
        self.client.force_login(self.admin)
        self.employe = Employe.objects.create(
            nom="Export", prenom="HS", matricule="EXPHS1", heures_supplementaires_autorisees=True,
        )
        # Site de 7 h : 8-12 / 13-16. Sortie à 17 h = 1 h sup selon le modèle,
        # 0 selon l'ancien calcul (8 h travaillées − 8 h).
        self.site = _site("Site 7h")
        self.jour = date(2026, 7, 1)
        Pointage.objects.create(
            employe=self.employe, site=self.site, date_pointage=self.jour, periode="matin",
            type_journee="normal", heure_arrivee=time(8, 0), heure_depart=time(12, 0),
        )
        self.apm = Pointage.objects.create(
            employe=self.employe, site=self.site, date_pointage=self.jour, periode="apres_midi",
            type_journee="normal", heure_arrivee=time(13, 0), heure_depart=time(17, 0),
        )

    def _export(self):
        return self.client.get(reverse("export_resume_excel"), {
            "date_debut": self.jour.isoformat(), "date_fin": self.jour.isoformat(),
        })

    def test_heures_sup_non_validees_ne_sont_pas_exportees(self):
        cellules = _cellules(self._export())
        self.assertFalse(any(c.startswith("H.sup") for c in cellules), cellules)
        self.assertTrue(any("H. Supp :\n0h00" in c for c in cellules))

    def test_heures_sup_validees_sont_celles_du_modele(self):
        Pointage.objects.filter(pk=self.apm.pk).update(heures_supplementaires_autorisees=True)
        cellules = _cellules(self._export())
        self.assertIn("H.sup : 1h00", cellules)
        self.assertTrue(any("H. Supp :\n1h00" in c for c in cellules), cellules)

    def test_nom_commencant_par_egal_n_est_pas_une_formule(self):
        Employe.objects.filter(pk=self.employe.pk).update(nom="=HYPERLINK(\"http://x\")")
        wb = load_workbook(io.BytesIO(self._export().content))
        valeurs = [c.value for row in wb.active.iter_rows() for c in row if isinstance(c.value, str)]
        self.assertFalse(any(v.startswith("=") for v in valeurs))


def _scan(employe, site, quand, mode="garde", **kwargs):
    from pointage.services import process_scan
    with patch("pointage.services.timezone.now", return_value=quand):
        return process_scan(
            matricule=employe.matricule, qr_token=str(employe.qr_code_token),
            site_id=site.id, mode=mode, **kwargs,
        )


def _aware(jour, hh, mm, ss=0):
    return timezone.make_aware(datetime.combine(jour, time(hh, mm, ss)))


class GardesTests(TestCase):
    def setUp(self):
        self.site = _site("Site garde audit")
        self.employe = Employe.objects.create(nom="Garde", prenom="Audit", matricule="GARDAUD1")
        self.lundi = date(2026, 8, 10)
        Pointage.objects.create(
            employe=self.employe, site=self.site, date_pointage=self.lundi,
            periode="nuit", type_journee="garde", statut="absent",
        )

    def test_sortie_peu_apres_la_plage_ferme_la_garde_et_alerte_le_rh(self):
        _scan(self.employe, self.site, _aware(self.lundi, 20, 0))
        result = _scan(self.employe, self.site, _aware(self.lundi + timedelta(days=1), 6, 30))
        self.assertEqual(result["code"], "fin_garde")
        garde = Pointage.objects.get(employe=self.employe, periode="nuit")
        self.assertEqual(garde.heures_travaillees, timedelta(hours=10, minutes=30))
        self.assertTrue(AnomaliePointage.objects.filter(
            employe=self.employe, type=AnomaliePointage.TYPE_OUTSIDE_HOURS,
            contexte__code_precis="FIN_GARDE_HORS_PLAGE",
        ).exists())

    def test_garde_oubliee_ne_fait_plus_planter_le_scan_du_soir_suivant(self):
        _scan(self.employe, self.site, _aware(self.lundi, 20, 0))
        # Mardi 20:05 : fermer la garde de lundi donnerait 24 h 05 et
        # violerait la contrainte de base (erreur 500 avant correction).
        result = _scan(self.employe, self.site, _aware(self.lundi + timedelta(days=1), 20, 5))
        self.assertEqual(result["code"], "GARDE_PRECEDENTE_NON_CLOTUREE")
        garde = Pointage.objects.get(employe=self.employe, periode="nuit")
        self.assertIsNone(garde.heure_depart)

    def test_double_scan_au_debut_de_garde_ne_ferme_pas_la_garde(self):
        _scan(self.employe, self.site, _aware(self.lundi, 20, 0, 0))
        result = _scan(self.employe, self.site, _aware(self.lundi, 20, 0, 20))
        self.assertEqual(result["code"], "DOUBLON")
        garde = Pointage.objects.get(employe=self.employe, periode="nuit")
        self.assertIsNone(garde.heure_depart)

    def test_garde_ouverte_n_a_pas_de_duree_figee(self):
        _scan(self.employe, self.site, _aware(self.lundi, 20, 0))
        garde = Pointage.objects.get(employe=self.employe, periode="nuit")
        self.assertEqual(garde.heures_travaillees, timedelta(0))

    def test_employe_inactif_en_mode_garde_recoit_le_message_generique(self):
        Employe.objects.filter(pk=self.employe.pk).update(actif=False)
        result = _scan(self.employe, self.site, _aware(self.lundi, 20, 0))
        self.assertEqual(result["code"], "QR_INVALIDE")


class ScanHorsLigneTests(TestCase):
    def setUp(self):
        self.site = _site("Site offline audit", fermeture_apm=time(17, 0))
        self.employe = Employe.objects.create(nom="Off", prenom="Line", matricule="OFFAUD1")
        self.jour = timezone.localtime(timezone.now()).date()

    def test_scan_hors_ligne_anterieur_a_un_scan_enregistre_est_signale(self):
        import uuid
        maintenant = _aware(self.jour, 9, 0)
        _scan(self.employe, self.site, maintenant, mode="auto")
        with patch("pointage.services.timezone.now", return_value=maintenant + timedelta(minutes=5)):
            from pointage.services import process_scan
            result = process_scan(
                matricule=self.employe.matricule, qr_token=str(self.employe.qr_code_token),
                site_id=self.site.id, mode="auto",
                client_event_id=str(uuid.uuid4()), captured_at=_aware(self.jour, 8, 0),
            )
        self.assertEqual(result["code"], "SCAN_HORS_ORDRE")


class ClotureJourneeTests(TestCase):
    def test_commande_signale_les_sorties_manquantes_sans_doublon(self):
        site = _site("Site cloture")
        employe = Employe.objects.create(nom="Clo", prenom="Ture", matricule="CLOT01")
        jour = date(2026, 7, 1)
        Pointage.objects.create(
            employe=employe, site=site, date_pointage=jour, periode="matin",
            type_journee="normal", heure_arrivee=time(8, 0),
        )
        call_command("cloture_journee", date=jour.isoformat(), stdout=io.StringIO())
        call_command("cloture_journee", date=jour.isoformat(), stdout=io.StringIO())
        self.assertEqual(AnomaliePointage.objects.filter(
            employe=employe, type=AnomaliePointage.TYPE_SORTIE_MANQUANTE,
        ).count(), 1)


class GelHeuresSupTests(TestCase):
    """Le gel ignorait l'heure d'arrivée ; le recalcul explicite était impossible."""

    def setUp(self):
        self.employe = Employe.objects.create(
            nom="Gel", prenom="HS", matricule="GELHS1", heures_supplementaires_autorisees=True,
        )
        self.site = _site("Site gel")
        self.noel = date(2026, 12, 25)
        JourFerie.objects.create(date=self.noel, nom="Noël")
        self.pointage = Pointage.objects.create(
            employe=self.employe, site=self.site, date_pointage=self.noel, periode="matin",
            type_journee="normal", heure_arrivee=time(8, 0), heure_depart=time(12, 0),
        )

    def test_correction_de_l_arrivee_recalcule_les_heures_sup_d_un_jour_ferie(self):
        self.assertEqual(self.pointage.heures_supplementaires, timedelta(hours=4))
        self.pointage.heure_arrivee = time(10, 0)
        self.pointage.save()
        self.pointage.refresh_from_db()
        self.assertEqual(self.pointage.heures_supplementaires, timedelta(hours=2))

    def test_commande_de_recalcul_apercu_puis_application(self):
        # Simule une valeur remise à zéro par la migration 0020 (le gel doit
        # être levé pour cela), puis vérifie que le gel la protège ensuite.
        with gel_heures_sup_leve():
            Pointage.objects.filter(pk=self.pointage.pk).update(heures_supplementaires=timedelta(0))
        self.pointage.save()
        self.pointage.refresh_from_db()
        self.assertEqual(self.pointage.heures_supplementaires, timedelta(0))

        out = io.StringIO()
        call_command("recalculer_heures_supplementaires", debut="2026-12-01", fin="2026-12-31", stdout=out)
        self.assertIn("0h00 → 4h00", out.getvalue())
        self.pointage.refresh_from_db()
        self.assertEqual(self.pointage.heures_supplementaires, timedelta(0))

        call_command(
            "recalculer_heures_supplementaires", debut="2026-12-01", fin="2026-12-31",
            appliquer=True, stdout=io.StringIO(),
        )
        self.pointage.refresh_from_db()
        self.assertEqual(self.pointage.heures_supplementaires, timedelta(hours=4))
        self.assertTrue(PointageAudit.objects.filter(pointage=self.pointage).exists())

        # Hors de la commande, le gel s'applique de nouveau.
        Pointage.objects.filter(pk=self.pointage.pk).update(heures_supplementaires=timedelta(0))
        self.pointage.refresh_from_db()
        self.assertEqual(self.pointage.heures_supplementaires, timedelta(hours=4))


class PagesSansTemplateTests(TestCase):
    """Trois pages pointaient vers un template inexistant (erreur 500)."""

    def setUp(self):
        self.admin = CustomUser.objects.create_user(username="rh_pages", password="x", role="admin")
        self.user = CustomUser.objects.create_user(username="user_pages", password="x", role="user")
        self.site = Site.objects.create(
            nom="Site Pages", adresse="A",
            heure_ouverture_matin=time(8, 0), heure_fermeture_matin=time(12, 0),
            heure_ouverture_apres_midi=time(13, 0), heure_fermeture_apres_midi=time(17, 0),
        )
        self.employe = Employe.objects.create(nom="Page", prenom="Test", matricule="PAGE01")
        self.pointage = Pointage.objects.create(
            employe=self.employe, site=self.site, date_pointage=date(2026, 7, 1),
            periode="matin", type_journee="normal", heure_arrivee=time(8, 0),
        )

    def _client(self, user):
        client = Client()
        client.force_login(user)
        return client

    def test_liste_des_postes_s_affiche(self):
        response = self._client(self.user).get(reverse("postes"))
        self.assertEqual(response.status_code, 200)

    def test_ancienne_page_index_redirige_vers_le_tableau_de_bord(self):
        response = self._client(self.user).get(reverse("index"))
        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)

    def test_suppression_d_un_pointage_reste_interdite_meme_au_rh(self):
        # Les corrections passent par le workflow d'anomalie : la page de
        # suppression ne doit jamais s'afficher (ni planter faute de template).
        response = self._client(self.admin).get(reverse("pointage_supprimer", args=[self.pointage.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Pointage.objects.filter(pk=self.pointage.pk).exists())


class ScannerWebQrInconnuTests(TestCase):
    """Un QR bien formé mais inconnu faisait planter le scanner Web (500)."""

    def setUp(self):
        self.user = CustomUser.objects.create_user(username="scan_inconnu", password="x", role="user")
        self.site = Site.objects.create(
            nom="Site QR", adresse="A",
            heure_ouverture_matin=time(8, 0), heure_fermeture_matin=time(12, 0),
            heure_ouverture_apres_midi=time(13, 0), heure_fermeture_apres_midi=time(17, 0),
        )
        self.client = Client()
        self.client.force_login(self.user)

    def test_qr_inconnu_est_refuse_proprement_et_trace(self):
        qr = "EMPLOYE:INCONNU99:7b0a0a4e-3f7e-4a3c-9a55-1d2b3c4d5e6f"
        fake_now = timezone.make_aware(datetime(2026, 7, 1, 9, 0))
        with patch("pointage.services.timezone.now", return_value=fake_now):
            response = self.client.post(reverse("scanner"), {"qr_data": qr, "site_id": self.site.id})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            AnomaliePointage.objects.filter(
                type=AnomaliePointage.TYPE_INVALID_QR, matricule_scanne="INCONNU99"
            ).exists()
        )

    def test_qr_d_un_employe_inactif_est_refuse_sans_erreur(self):
        employe = Employe.objects.create(nom="In", prenom="Actif", matricule="INACT01", actif=False)
        qr = f"EMPLOYE:{employe.matricule}:{employe.qr_code_token}"
        fake_now = timezone.make_aware(datetime(2026, 7, 1, 9, 0))
        with patch("pointage.services.timezone.now", return_value=fake_now):
            response = self.client.post(reverse("scanner"), {"qr_data": qr, "site_id": self.site.id})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Pointage.objects.filter(employe=employe).exists())


class ConnexionWebTests(TestCase):
    """Connexion sans limite de tentatives ; déconnexion possible par un simple lien."""

    def setUp(self):
        self.user = CustomUser.objects.create_user(username="agent_cx", password="bon-mot-de-passe")

    def _login(self, password):
        return self.client.post(reverse("login"), {"username": "agent_cx", "password": password})

    def test_compte_bloque_apres_cinq_echecs_meme_avec_le_bon_mot_de_passe(self):
        for _ in range(5):
            self._login("mauvais")
        reponse = self._login("bon-mot-de-passe")
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, "Trop de tentatives")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_un_succes_remet_le_compteur_a_zero(self):
        for _ in range(4):
            self._login("mauvais")
        self.assertEqual(self._login("bon-mot-de-passe").status_code, 302)
        self.client.logout()
        for _ in range(4):
            self._login("mauvais")
        self.assertEqual(self._login("bon-mot-de-passe").status_code, 302)

    def test_x_forwarded_for_ignore_sans_proxy_declare(self):
        # 30 échecs depuis la même adresse réelle, en changeant X-Forwarded-For.
        for i in range(30):
            self.client.post(
                reverse("login"), {"username": f"inconnu{i}", "password": "x"},
                HTTP_X_FORWARDED_FOR=f"10.0.0.{i}",
            )
        reponse = self.client.post(
            reverse("login"), {"username": "agent_cx", "password": "bon-mot-de-passe"},
            HTTP_X_FORWARDED_FOR="10.9.9.9",
        )
        self.assertContains(reponse, "Trop de tentatives")

    def test_connexion_mobile_bloquee_par_compte(self):
        for _ in range(5):
            self.client.post("/api/mobile/auth/login/", {"username": "agent_cx", "password": "mauvais"},
                             content_type="application/json")
        reponse = self.client.post("/api/mobile/auth/login/",
                                   {"username": "agent_cx", "password": "bon-mot-de-passe"},
                                   content_type="application/json")
        self.assertEqual(reponse.status_code, 429)

    def test_deconnexion_par_get_ne_deconnecte_pas(self):
        self.client.force_login(self.user)
        self.client.get(reverse("logout"))
        self.assertIn("_auth_user_id", self.client.session)
        self.client.post(reverse("logout"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_login_admin_redirige_vers_la_connexion_unifiee(self):
        reponse = self.client.get("/admin/login/?next=/admin/")
        self.assertEqual(reponse.status_code, 302)
        self.assertTrue(reponse["Location"].startswith("/login/"))


class ListePointagesTests(TestCase):
    """Paramètres invalides → 500 ; sans filtre, toute la table chargée."""

    def setUp(self):
        self.user = CustomUser.objects.create_user(username="agent_liste", password="x", role="admin")
        self.client.force_login(self.user)
        self.site = _site("Site liste")
        self.employe = Employe.objects.create(nom="Liste", prenom="P", matricule="LST1")

    def _pointage(self, jour):
        return Pointage.objects.create(
            employe=self.employe, site=self.site, date_pointage=jour, periode="matin",
            type_journee="normal", heure_arrivee=time(8, 0), heure_depart=time(12, 0),
        )

    def test_parametres_invalides_ne_provoquent_pas_d_erreur(self):
        reponse = self.client.get(reverse("pointages"), {
            "employe": "abc", "site": "x", "poste": "1 OR 1", "date_debut": "xx", "page": "zz",
        })
        self.assertEqual(reponse.status_code, 200)

    def test_periode_par_defaut_limitee_a_31_jours(self):
        aujourd_hui = timezone.localtime(timezone.now()).date()
        self._pointage(aujourd_hui)
        self._pointage(aujourd_hui - timedelta(days=90))
        reponse = self.client.get(reverse("pointages"))
        self.assertEqual(reponse.context["total_journees"], 1)
        self.assertEqual(reponse.context["filter_date_fin"], aujourd_hui.isoformat())

    def test_nombre_de_requetes_independant_du_nombre_de_pointages(self):
        aujourd_hui = timezone.localtime(timezone.now()).date()
        self._pointage(aujourd_hui)
        url = reverse("pointages")
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as peu:
            self.client.get(url)
        for i in range(1, 11):
            self._pointage(aujourd_hui - timedelta(days=i))
        with CaptureQueriesContext(connection) as beaucoup:
            self.client.get(url)
        self.assertEqual(len(peu), len(beaucoup))

    def test_statut_journee_date_invalide_renvoie_400(self):
        reponse = self.client.get(f"/api/statut-journee/{self.employe.pk}/", {"date": "xx"})
        self.assertEqual(reponse.status_code, 400)


class ExportBorneTests(TestCase):
    def setUp(self):
        self.client.force_login(CustomUser.objects.create_user(username="rh_borne", password="x", role="admin"))

    def test_periode_trop_longue_refusee(self):
        reponse = self.client.get(reverse("export_resume_excel"), {
            "date_debut": "2020-01-01", "date_fin": "2026-01-01",
        })
        self.assertEqual(reponse.status_code, 400)

    def test_dates_inversees_refusees(self):
        reponse = self.client.get(reverse("export_resume_excel"), {
            "date_debut": "2026-02-01", "date_fin": "2026-01-01",
        })
        self.assertEqual(reponse.status_code, 400)


class ApprobationDemandeTests(TestCase):
    """Une demande dont l'application échoue ne doit rien laisser en base."""

    def setUp(self):
        self.rh = CustomUser.objects.create_superuser(username="rh_dem", password="x", role="admin")
        self.client.force_login(self.rh)
        self.employe = Employe.objects.create(nom="Avant", prenom="P", matricule="DEM1")

    def test_echec_d_application_ne_modifie_rien(self):
        from pointage.models import DemandeModification
        demande = DemandeModification.objects.create(
            demandeur=self.rh, type_action="update", cible="employe", cible_id=self.employe.pk,
            # « prenom » manquant : l'application échoue.
            donnees={"nom": "Après", "matricule": "DEM1"},
        )
        url = reverse("admin:demande_approuver", args=[demande.pk])
        self.client.post(url)
        demande.refresh_from_db()
        self.employe.refresh_from_db()
        self.assertEqual(demande.statut, "en_attente")
        self.assertEqual(self.employe.nom, "Avant")

    def test_approbation_reussie(self):
        from pointage.models import DemandeModification
        demande = DemandeModification.objects.create(
            demandeur=self.rh, type_action="update", cible="employe", cible_id=self.employe.pk,
            donnees={"nom": "Après", "prenom": "P", "matricule": "DEM1"},
        )
        self.client.post(reverse("admin:demande_approuver", args=[demande.pk]))
        demande.refresh_from_db()
        self.employe.refresh_from_db()
        self.assertEqual(demande.statut, "approuvee")
        self.assertEqual(self.employe.nom, "Après")

class FiltreToJsTests(TestCase):
    """Les données des graphiques passaient par « |safe » sur des listes Python."""

    def test_tojs_produit_du_json_sans_balise_fermante(self):
        from pointage.templatetags.pointage_filters import tojs
        rendu = tojs(["Lun", "</script><script>alert(1)</script>", 3])
        self.assertNotIn("</script>", rendu)
        self.assertTrue(rendu.startswith('["Lun", "\\u003C/script'))

    def test_tableau_de_bord_rend_les_graphiques_en_json(self):
        self.client.force_login(CustomUser.objects.create_user(username="rh_js", password="x", role="admin"))
        contenu = self.client.get(reverse("dashboard")).content.decode()
        # Les jours de la semaine arrivent maintenant en JSON (guillemets doubles).
        self.assertIn('labels: ["', contenu)
        self.assertNotIn("labels: ['Lun'", contenu)