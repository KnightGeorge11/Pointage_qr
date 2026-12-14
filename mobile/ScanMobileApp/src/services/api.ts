import axios from 'axios';
import AsyncStorage from '@react-native-async-storage/async-storage';
import * as SecureStore from 'expo-secure-store';
import { DEFAULT_API_URL, STORAGE_KEYS } from '../utils/constants';

export interface Site {
  id: number;
  nom: string;
  adresse?: string;
  heure_ouverture_matin?: string;
  heure_fermeture_matin?: string;
  heure_ouverture_apres_midi?: string;
  heure_fermeture_apres_midi?: string;
}

export interface Employee {
  id: number;
  nom_complet: string;
  matricule: string;
  poste?: string;
}

export interface ApiResponse {
  status: 'success' | 'warning' | 'error';
  message?: string;
  data: any;
}

export interface ApiStatus {
  connected: boolean;
  baseUrl: string;
  lastCheck?: Date | null;
  environment?: string;
}

export interface ConnectionTestResult {
  success: boolean;
  message?: string;
  url?: string;
  responseTime?: number;
}

export interface CheckFirstScanResponse {
  prochain_scan?: string;
  mode_attendu?: string;
  first_scan?: boolean;
  periode?: string;
  date?: string;
  garde_planifiee?: boolean;
  garde_en_cours?: {
    id: number;
    date_pointage: string;
    heure_arrivee: string;
  };
  employe: Employee;
  site: {
    id: number;
    nom: string;
  };
}

export interface TodayPointage {
  id: number;
  employe_nom: string;
  employe_matricule: string;
  employe_poste?: string;
  site?: string;
  site_id?: number;
  date_pointage: string;
  periode: 'matin' | 'apres_midi' | 'nuit';
  type_journee: 'normal' | 'garde';
  heure_arrivee?: string;
  heure_depart?: string;
  retard?: string;
  heures_travaillees?: string;
  statut: string;
}

const getBaseUrl = async (): Promise<string> => {
  try {
    const stored = await AsyncStorage.getItem(STORAGE_KEYS.API_URL);
    return (stored || DEFAULT_API_URL).replace(/\/+$/, '');
  } catch {
    return DEFAULT_API_URL;
  }
};

const getScannerToken = async (): Promise<string | null> => {
  try {
    return await SecureStore.getItemAsync(STORAGE_KEYS.API_TOKEN);
  } catch {
    return null;
  }
};

export const setScannerToken = async (token: string): Promise<void> => {
  await SecureStore.setItemAsync(STORAGE_KEYS.API_TOKEN, token.trim());
  await refreshApi();
};

export interface CurrentUser {
  username: string;
  first_name: string;
  last_name: string;
  is_staff: boolean;
}

export const getCurrentUser = async (): Promise<CurrentUser | null> => {
  try {
    const raw = await AsyncStorage.getItem(STORAGE_KEYS.CURRENT_USER);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
};

export const clearAuth = async (): Promise<void> => {
  await SecureStore.deleteItemAsync(STORAGE_KEYS.API_TOKEN);
  await AsyncStorage.removeItem(STORAGE_KEYS.CURRENT_USER);
  await refreshApi();
};

// ─── Session expirée (HTTP 401) ──────────────────────────────────────────────
// Le jeton est unique par utilisateur : une déconnexion sur un autre appareil
// l'invalide ici. Sur 401 d'un appel authentifié, on purge le jeton local et
// on prévient AppContext, qui repasse isAuthenticated à false (AppNavigator
// affiche alors l'écran Login). La file hors ligne n'est PAS purgée.
let unauthorizedHandler: (() => void) | null = null;
let handlingUnauthorized = false;

export const setUnauthorizedHandler = (handler: (() => void) | null): void => {
  unauthorizedHandler = handler;
};

const handleUnauthorized = async (): Promise<void> => {
  if (handlingUnauthorized) return;
  handlingUnauthorized = true;
  try {
    // Plusieurs requêtes peuvent recevoir 401 en même temps : seule la
    // première (jeton encore présent) purge et prévient l'interface.
    if (!(await getScannerToken())) return;
    try {
      await clearAuth();
    } catch {
      // Purge best effort : on renvoie quand même au login.
    }
    unauthorizedHandler?.();
  } finally {
    handlingUnauthorized = false;
  }
};

/** Erreur sans réponse HTTP (réseau coupé, timeout) — seul cas où un scan
 * est mis en file hors ligne. Une URL serveur non configurée n'en est pas un. */
const isNetworkError = (error: any): boolean => !error?.response && !error?.isConfigError;

let pendingQueueLock: Promise<void> = Promise.resolve();

const withPendingQueueLock = async <T>(operation: () => Promise<T>): Promise<T> => {
  const previous = pendingQueueLock;
  let release!: () => void;
  pendingQueueLock = new Promise<void>((resolve) => { release = resolve; });
  await previous;
  try { return await operation(); } finally { release(); }
};

const createApi = (baseURL: string, token: string | null) => {
  const instance = axios.create({
    baseURL,
    timeout: 15000,
    headers: {
      'Content-Type': 'application/json',
      'Accept': 'application/json',
      ...(token ? { 'Authorization': `Token ${token}` } : {}),
    },
  });

  // URL serveur vide (premier lancement, aucune valeur par défaut) : refuser
  // la requête avec un message clair plutôt que d'appeler une URL relative.
  instance.interceptors.request.use((config) => {
    if (!config.baseURL && !/^https?:\/\//i.test(config.url || '')) {
      const error: any = new Error("Adresse du serveur non configurée. Renseignez-la dans l'écran Configuration.");
      error.isConfigError = true;
      return Promise.reject(error);
    }
    return config;
  });

  // Installer l'intercepteur sur CHAQUE nouvelle instance. refreshApi()
  // recrée l'instance après login/logout/changement d'URL : l'ancien code
  // n'attachait l'intercepteur qu'à l'instance initiale, ce qui faisait
  // perdre la normalisation des erreurs réseau après un refresh.
  instance.interceptors.response.use(
    (response) => response,
    (error) => {
      if (error?.isConfigError) return Promise.reject(error);
      if (!error.response) {
        if (error.code === 'ECONNABORTED') {
          error.message = 'Timeout : le serveur ne répond pas';
        } else {
          error.message = 'Impossible de joindre le serveur';
        }
        return Promise.reject(error);
      }
      // Réponse HTTP avec corps : message métier de l'API (`message`), sinon
      // `detail` (erreurs DRF : 401 jeton invalide, 403, 404...).
      const status = error.response.status;
      const data = error.response.data;
      const serverMessage = (data && typeof data === 'object') ? (data.message ?? data.detail) : undefined;
      if (status === 401) {
        error.message = 'Session expirée, reconnectez-vous.';
        // Seulement si un jeton a été envoyé : un 401 du login (mauvais mot
        // de passe) ne doit pas déclencher de « session expirée ».
        const sentToken = Boolean(error.config?.headers?.Authorization);
        if (sentToken && !String(error.config?.url || '').includes('/auth/login/')) {
          handleUnauthorized();
        }
      } else {
        error.message = serverMessage || `Erreur serveur (HTTP ${status})`;
      }
      return Promise.reject(error);
    }
  );

  return instance;
};

let api = createApi(DEFAULT_API_URL, null);

const refreshApi = async () => {
  const url = await getBaseUrl();
  const token = await getScannerToken();
  api = createApi(url, token);
};

export const testConnection = async (overrideUrl?: string): Promise<ConnectionTestResult> => {
  // Si overrideUrl est fourni (candidat pas encore enregistré, saisi dans
  // ConfigScreen), on teste CETTE url directement sans jamais toucher à
  // l'instance axios partagée — comme côté desktop, aucun autre écran ne
  // doit voir la config bouger tant que ce n'est pas confirmé par
  // "Sauvegarder".
  const targetUrl = (overrideUrl || await getBaseUrl()).replace(/\/+$/, '');
  if (!targetUrl) {
    return { success: false, message: 'Adresse du serveur non configurée', url: '', responseTime: 0 };
  }
  const startTime = Date.now();
  try {
    const response = await axios.get(`${targetUrl}/api/mobile/test/`, { timeout: 10000 });
    const responseTime = Date.now() - startTime;
    if (response.data?.status === 'success') {
      return { success: true, message: 'Connecté', url: targetUrl, responseTime };
    }
    return { success: false, message: 'Réponse inattendue du serveur', url: targetUrl, responseTime };
  } catch (error: any) {
    return {
      success: false,
      message: error.message || 'Erreur inconnue',
      url: targetUrl,
      responseTime: Date.now() - startTime,
    };
  }
};

export const checkStatus = async (): Promise<ApiStatus> => {
  const result = await testConnection();
  return {
    connected: result.success,
    baseUrl: result.url || await getBaseUrl(),
    lastCheck: new Date(),
  };
};

export const initializeApi = async (): Promise<boolean> => {
  await refreshApi();
  const result = await testConnection();
  return result.success;
};

/**
 * Prépare une nouvelle session.
 * L'URL serveur est persistée séparément du token et n'est jamais supprimée
 * lors d'une déconnexion. On reconstruit systématiquement le client Axios
 * depuis cette URL avant chaque login.
 */
export const prepareForLogin = async (): Promise<ConnectionTestResult> => {
  await refreshApi();
  return testConnection(await getBaseUrl());
};

export const setBaseUrl = async (url: string): Promise<void> => {
  const cleanUrl = url.trim().replace(/\/+$/, '');
  await AsyncStorage.setItem(STORAGE_KEYS.API_URL, cleanUrl);
  await refreshApi();
};

export const getCurrentServerUrl = (): string => {
  return api.defaults.baseURL || DEFAULT_API_URL;
};

// ─── File hors ligne ─────────────────────────────────────────────────────────

interface ScanPayload {
  employee_qr: string;
  site_id: number;
  mode: 'day' | 'night';
  force_new: boolean;
  client_event_id: string;
}

/** Scan mis en file sans réseau. `captured_at` = heure de capture (seul cas
 * où elle est envoyée) ; `operator` = username de l'opérateur qui a scanné. */
export interface PendingScan extends ScanPayload {
  captured_at: string;
  operator?: string;
  queued_at?: string;
}

/** Scan hors ligne refusé par le serveur au rejeu. Le QR complet (avec son
 * jeton secret) n'est pas conservé : seul le matricule l'est, pour affichage. */
export interface RejectedScan {
  client_event_id: string;
  matricule: string;
  site_id: number;
  mode: 'day' | 'night';
  captured_at: string;
  operator?: string;
  code?: string;
  message: string;
  rejected_at: string;
}

export interface SyncResult {
  synced: number;
  rejected: number;
  remaining: number;
}

/**
 * UUID v4 pour client_event_id (dédoublonnage côté serveur).
 * - crypto.randomUUID / crypto.getRandomValues si le moteur JS les fournit ;
 * - sinon repli sur Math.random : Hermes (React Native 0.81) n'expose pas
 *   `crypto` sans polyfill et le projet n'embarque ni expo-crypto ni
 *   react-native-get-random-values. Ce repli n'est pas cryptographique mais
 *   suffit pour l'unicité d'un identifiant d'événement (122 bits aléatoires,
 *   et le serveur refuse un même id réutilisé pour un autre employé/site).
 *   Pour un aléa fiable partout : ajouter expo-crypto et utiliser randomUUID().
 */
const generateEventId = (): string => {
  const cryptoApi: any = (globalThis as any).crypto;
  if (typeof cryptoApi?.randomUUID === 'function') {
    return cryptoApi.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (typeof cryptoApi?.getRandomValues === 'function') {
    cryptoApi.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
};

const readList = async <T>(key: string): Promise<T[]> => {
  try {
    const raw = await AsyncStorage.getItem(key);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
};

/** Un élément sans `operator` vient d'une version antérieure de l'app :
 * il est rejoué par l'opérateur connecté plutôt que bloqué pour toujours. */
const belongsTo = (item: PendingScan, username?: string | null): boolean =>
  Boolean(username) && (!item.operator || item.operator === username);

const enqueuePendingScan = async (item: PendingScan): Promise<void> => {
  await withPendingQueueLock(async () => {
    const pending = await readList<PendingScan>(STORAGE_KEYS.PENDING_SCANS);
    if (!pending.some((p) => p.client_event_id === item.client_event_id)) {
      pending.push(item);
      await AsyncStorage.setItem(STORAGE_KEYS.PENDING_SCANS, JSON.stringify(pending));
    }
  });
};

const matriculeFromQr = (qr: string): string => {
  const parts = String(qr || '').split(':');
  return (parts[0] === 'EMPLOYE' ? parts[1] : parts[0]) || '?';
};

const toRejected = (item: PendingScan, message: string, code?: string): RejectedScan => ({
  client_event_id: item.client_event_id,
  matricule: matriculeFromQr(item.employee_qr),
  site_id: item.site_id,
  mode: item.mode,
  captured_at: item.captured_at,
  operator: item.operator,
  code,
  message,
  rejected_at: new Date().toISOString(),
});

let syncInFlight: Promise<SyncResult> | null = null;

const runSync = async (): Promise<SyncResult> => {
  const user = await getCurrentUser();
  const queue = await readList<PendingScan>(STORAGE_KEYS.PENDING_SCANS);
  // Pas d'opérateur connecté (déconnecté, session expirée) : rien à rejouer.
  if (!user?.username || queue.length === 0) {
    return { synced: 0, rejected: 0, remaining: queue.length };
  }

  const attemptedIds = new Set<string>();
  const keep: PendingScan[] = [];
  const rejected: RejectedScan[] = [];
  let synced = 0;

  for (const item of queue) {
    // Les scans d'un autre opérateur attendent sa reconnexion.
    if (!belongsTo(item, user.username)) continue;
    attemptedIds.add(item.client_event_id);
    const { operator: _operator, queued_at: _queuedAt, ...body } = item;
    try {
      const response = await api.post('/api/mobile/scan/record/', body);
      if (response.data?.status === 'success') {
        synced++;
      } else if (response.data?.status === 'warning') {
        // Décision métier définitive (doublon, hors plage, trop ancien...) :
        // le rejouer reproduirait le même refus. On le garde visible dans
        // la liste des scans rejetés au lieu de le perdre en silence.
        rejected.push(toRejected(item, response.data?.message || 'Scan refusé par le serveur', response.data?.code));
      } else {
        keep.push(item);
      }
    } catch (error: any) {
      const status = error?.response?.status;
      const retryable = !error?.response || status === 401 || status === 408 || status === 409 || status === 429 || status >= 500;
      if (retryable) {
        // Réseau coupé, session expirée (l'intercepteur renvoie au login),
        // serveur indisponible : on garde le scan et on s'arrête là.
        keep.push(item);
        break;
      }
      // Refus 4xx non rejouable : visible dans les scans rejetés.
      rejected.push(toRejected(item, error?.message || `Scan refusé (HTTP ${status})`, error?.response?.data?.code));
    }
  }

  let remaining = 0;
  await withPendingQueueLock(async () => {
    const latest = await readList<PendingScan>(STORAGE_KEYS.PENDING_SCANS);
    // Fusion : seuls les éléments réellement tentés sont retirés ; ceux non
    // tentés (autre opérateur, après un `break`, ajoutés pendant le rejeu)
    // restent dans la file, dans leur ordre.
    const untouched = latest.filter((item) => !attemptedIds.has(item.client_event_id));
    const next = [...keep, ...untouched];
    remaining = next.length;
    await AsyncStorage.setItem(STORAGE_KEYS.PENDING_SCANS, JSON.stringify(next));
    if (rejected.length) {
      const previous = await readList<RejectedScan>(STORAGE_KEYS.REJECTED_SCANS);
      await AsyncStorage.setItem(STORAGE_KEYS.REJECTED_SCANS, JSON.stringify([...previous, ...rejected]));
    }
  });
  return { synced, rejected: rejected.length, remaining };
};

export const apiService = {
  initialize: initializeApi,
  testConnection,
  checkStatus,
  setBaseUrl,
  getCurrentServerUrl,
  prepareForLogin,
  getCurrentUser,

  async login(username: string, password: string): Promise<CurrentUser> {
    // Toujours reconstruire le client à partir de l'URL persistée avant
    // l'authentification. Cela évite qu'une ancienne instance Axios/token
    // provenant de la session précédente bloque une nouvelle connexion.
    await refreshApi();

    const response = await api.post('/api/mobile/auth/login/', { username, password });
    if (response.data.status !== 'success') {
      throw new Error(response.data.message || 'Erreur de connexion');
    }

    const { token, user } = response.data.data;
    if (!token || !user) {
      throw new Error('Réponse d\'authentification invalide');
    }

    await AsyncStorage.setItem(STORAGE_KEYS.CURRENT_USER, JSON.stringify(user));
    await setScannerToken(token);
    return user;
  },

  async logout(): Promise<void> {
    try {
      await api.post('/api/mobile/auth/logout/');
    } catch {
      // La déconnexion locale doit rester possible même si le serveur
      // est momentanément inaccessible.
    } finally {
      // IMPORTANT : clearAuth ne touche jamais STORAGE_KEYS.API_URL.
      // L'adresse du serveur survit donc à toutes les déconnexions.
      await clearAuth();
    }
  },

  async isAuthenticated(): Promise<boolean> {
    const token = await getScannerToken();
    const user = await getCurrentUser();
    return Boolean(token && user?.username);
  },

  async isServerAvailable(): Promise<boolean> {
    const result = await testConnection();
    return result.success;
  },

  async getSites(): Promise<Site[]> {
    const cachedSites = await AsyncStorage.getItem(STORAGE_KEYS.CACHED_SITES);
    const cacheTimestamp = await AsyncStorage.getItem(STORAGE_KEYS.CACHED_SITES_TIMESTAMP);
    const cacheValid = cacheTimestamp && Date.now() - parseInt(cacheTimestamp) < 300_000;

    if (cachedSites && cacheValid) return JSON.parse(cachedSites);

    try {
      const response = await api.get<ApiResponse>('/api/mobile/sites/');
      if (response.data.status === 'success' && Array.isArray(response.data.data)) {
        const sites: Site[] = response.data.data;
        await AsyncStorage.setItem(STORAGE_KEYS.CACHED_SITES, JSON.stringify(sites));
        await AsyncStorage.setItem(STORAGE_KEYS.CACHED_SITES_TIMESTAMP, Date.now().toString());
        return sites;
      }
      throw new Error(response.data.message || 'Erreur récupération des sites');
    } catch (error: any) {
      if (cachedSites) return JSON.parse(cachedSites);
      throw error;
    }
  },

  async syncSites(): Promise<Site[]> {
    await AsyncStorage.removeItem(STORAGE_KEYS.CACHED_SITES);
    await AsyncStorage.removeItem(STORAGE_KEYS.CACHED_SITES_TIMESTAMP);
    return this.getSites();
  },

  /** `employeeQr` = contenu complet du QR (EMPLOYE:matricule:token), pas un matricule. */
  async checkFirstScan(employeeQr: string, siteId: number): Promise<CheckFirstScanResponse> {
    const response = await api.post<ApiResponse>('/api/mobile/scan/check-first/', {
      employee_qr: employeeQr,
      site_id: siteId,
    });
    if (response.data.status === 'success') return response.data.data;
    throw new Error(response.data.message || 'Erreur vérification scan');
  },

  /**
   * Enregistre un scan.
   * - En ligne : envoie `client_event_id` mais PAS `captured_at` — l'heure
   *   de pointage est celle du serveur, jamais l'horloge du téléphone.
   * - Sans réseau (ou session expirée) : le scan est mis en file avec
   *   l'heure de capture (`captured_at`) et l'opérateur connecté ; il sera
   *   rejoué plus tard par syncPendingScans() avec le même client_event_id.
   * Retourne `{ status: 'queued', ... }` quand le scan est mis en file.
   */
  async recordScan(
    employeeQr: string, siteId: number, mode: 'day' | 'night' = 'day',
    options: { forceNew?: boolean; } = {}
  ): Promise<any> {
    const capturedAt = new Date().toISOString();
    const payload: ScanPayload = {
      employee_qr: employeeQr,
      site_id: siteId,
      mode,
      force_new: options.forceNew ?? false,
      client_event_id: generateEventId(),
    };
    const user = await getCurrentUser();
    const operator = user?.username ?? '';

    const queueIt = async (reason: string) => {
      await enqueuePendingScan({ ...payload, captured_at: capturedAt, operator, queued_at: new Date().toISOString() });
      return {
        status: 'queued',
        code: 'SCAN_HORS_LIGNE',
        message: reason,
        data: { offline: true },
      };
    };

    // Rejouer d'abord les scans en attente de cet opérateur, pour garder
    // l'ordre chronologique (ex. arrivée hors ligne puis départ en ligne).
    // S'il en reste (réseau toujours coupé, serveur en erreur), le nouveau
    // scan va lui aussi en file derrière eux.
    await this.syncPendingScans().catch(() => undefined);
    const stillPending = await this.getPendingScanSummary().catch(() => ({ mine: 0, others: 0 }));
    if (stillPending.mine > 0) {
      return queueIt('Enregistré hors ligne — sera envoyé au retour du réseau (des scans précédents sont encore en attente).');
    }

    try {
      const response = await api.post('/api/mobile/scan/record/', payload);
      return response.data;
    } catch (error: any) {
      if (isNetworkError(error)) {
        return queueIt('Enregistré hors ligne — sera envoyé au retour du réseau.');
      }
      if (error.response?.status === 401 && operator) {
        // Le scan reste en file et sera rejoué quand ce même opérateur se
        // sera reconnecté ; l'intercepteur a déjà renvoyé vers le login.
        return queueIt('Session expirée : scan conservé, il sera envoyé après reconnexion.');
      }
      throw error;
    }
  },

  /** Nombre de scans en attente : ceux de l'opérateur connecté (`mine`) et
   * ceux d'autres opérateurs (`others`, rejoués seulement à leur reconnexion). */
  async getPendingScanSummary(): Promise<{ mine: number; others: number }> {
    const queue = await readList<PendingScan>(STORAGE_KEYS.PENDING_SCANS);
    const user = await getCurrentUser();
    const mine = queue.filter((item) => belongsTo(item, user?.username)).length;
    return { mine, others: queue.length - mine };
  },

  /** Scans hors ligne refusés par le serveur au rejeu (avec son message). */
  async getRejectedScans(): Promise<RejectedScan[]> {
    return readList<RejectedScan>(STORAGE_KEYS.REJECTED_SCANS);
  },

  async clearRejectedScans(): Promise<void> {
    await AsyncStorage.removeItem(STORAGE_KEYS.REJECTED_SCANS);
  },

  /**
   * Rejoue la file hors ligne de l'opérateur connecté (les scans des autres
   * opérateurs restent en attente). Un seul rejeu à la fois.
   */
  syncPendingScans(): Promise<SyncResult> {
    if (!syncInFlight) {
      syncInFlight = runSync().finally(() => { syncInFlight = null; });
    }
    return syncInFlight;
  },

  async saveSelectedSite(site: Site): Promise<void> {
    await AsyncStorage.setItem(STORAGE_KEYS.SELECTED_SITE, JSON.stringify(site));
  },

  async getSelectedSite(): Promise<Site | null> {
    const str = await AsyncStorage.getItem(STORAGE_KEYS.SELECTED_SITE);
    return str ? JSON.parse(str) : null;
  },

  async clearSelectedSite(): Promise<void> {
    await AsyncStorage.removeItem(STORAGE_KEYS.SELECTED_SITE);
  },

  async getTodayPointages(siteId?: number | null, date?: string): Promise<{
    count: number;
    date: string;
    data: TodayPointage[];
  }> {
    let url = '/api/mobile/pointages/today/';
    const params: string[] = [];
    if (siteId) params.push(`site_id=${encodeURIComponent(String(siteId))}`);
    if (date)   params.push(`date=${encodeURIComponent(date)}`);
    if (params.length) url += '?' + params.join('&');
    const response = await api.get(url);
    if (response.data.status === 'success') return response.data;
    throw new Error(response.data.message || 'Erreur journal du jour');
  },

  async getServerStatus(): Promise<{ status: string; timestamp: string }> {
    try {
      const response = await api.get('/api/mobile/test/');
      return { status: response.data.status, timestamp: new Date().toISOString() };
    } catch {
      return { status: 'offline', timestamp: new Date().toISOString() };
    }
  },
};

export { api, getBaseUrl };
