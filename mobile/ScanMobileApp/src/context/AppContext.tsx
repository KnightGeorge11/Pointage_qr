import React, { createContext, useContext, useState, useEffect } from 'react'
import { Alert } from 'react-native'
import AsyncStorage from '@react-native-async-storage/async-storage'
import { Site, apiService, CurrentUser, setUnauthorizedHandler } from '../services/api'
import { DEFAULT_API_URL, STORAGE_KEYS } from '../utils/constants'

export type ApiStatus = {
  connected: boolean
  baseUrl: string
  lastCheck?: Date | null
  environment?: string
}

type AppContextType = {
  selectedSite: Site | null
  setSelectedSite: (site: Site | null) => void
  sites: Site[]
  setSites: (sites: Site[]) => void
  apiStatus: ApiStatus
  setApiStatus: (status: ApiStatus) => void
  isAuthenticated: boolean
  currentUser: CurrentUser | null
  authChecked: boolean
  login: (username: string, password: string) => Promise<void>
  logout: () => Promise<void>
}

const AppContext = createContext<AppContextType | undefined>(undefined)

export const AppProvider = ({ children }: any) => {
  const [selectedSite, setSelectedSiteState] = useState<Site | null>(null)
  const [sites, setSites] = useState<Site[]>([])
  const [apiStatus, setApiStatus] = useState<ApiStatus>({
    // L'état reste faux jusqu'à ce que initialize() ait réellement testé l'API.
    // Ne pas afficher une connexion réussie avant la réponse du serveur.
    connected: false,
    baseUrl: DEFAULT_API_URL,
  })
  const [isAuthenticated, setIsAuthenticated] = useState(false)
  const [currentUser, setCurrentUser] = useState<CurrentUser | null>(null)
  const [authChecked, setAuthChecked] = useState(false)

  // HTTP 401 sur un appel authentifié : api.ts a déjà purgé le jeton local ;
  // repasser isAuthenticated à false fait basculer AppNavigator sur Login.
  // Les scans en file hors ligne sont conservés et seront rejoués quand le
  // même opérateur se reconnectera.
  useEffect(() => {
    setUnauthorizedHandler(() => {
      setCurrentUser(null)
      setIsAuthenticated(false)
      Alert.alert('Session expirée', 'Session expirée, reconnectez-vous.')
    })
    return () => setUnauthorizedHandler(null)
  }, [])

  useEffect(() => {
    const loadSavedData = async () => {
      try {
        const saved = await AsyncStorage.getItem(STORAGE_KEYS.SELECTED_SITE)
        if (saved) setSelectedSiteState(JSON.parse(saved))

        const savedUrl = await AsyncStorage.getItem(STORAGE_KEYS.API_URL)
        if (savedUrl) {
          setApiStatus(prev => ({ ...prev, baseUrl: savedUrl }))
        }

        const connected = await apiService.initialize()
        setApiStatus(prev => ({
          ...prev,
          connected,
          baseUrl: apiService.getCurrentServerUrl(),
          lastCheck: new Date(),
        }))

        const authenticated = await apiService.isAuthenticated()
        if (authenticated) {
          const user = await apiService.getCurrentUser()
          if (user) {
            setIsAuthenticated(true)
            setCurrentUser(user)
          }
        }
      } catch (err) {
        console.error('Erreur chargement données:', err)
      } finally {
        setAuthChecked(true)
      }
    }
    loadSavedData()
  }, [])

  const setSelectedSite = async (site: Site | null) => {
    try {
      if (site) {
        await AsyncStorage.setItem(STORAGE_KEYS.SELECTED_SITE, JSON.stringify(site))
      } else {
        await AsyncStorage.removeItem(STORAGE_KEYS.SELECTED_SITE)
      }
      setSelectedSiteState(site)
    } catch (err) {
      console.error('Erreur setSelectedSite:', err)
    }
  }

  const login = async (username: string, password: string) => {
    // Le login est maintenant autonome : apiService.login() relit
    // systématiquement l'URL persistée et reconstruit Axios avant l'appel.
    // On ne bloque donc plus une nouvelle session sur l'ancien état de
    // connexion ou sur un test manuel de la configuration.
    const user = await apiService.login(username, password)
    setCurrentUser(user)
    setIsAuthenticated(true)

    setApiStatus(prev => ({
      ...prev,
      connected: true,
      baseUrl: apiService.getCurrentServerUrl(),
      lastCheck: new Date(),
    }))
  }

  const logout = async () => {
    await apiService.logout()
    setCurrentUser(null)
    setIsAuthenticated(false)
    setApiStatus(prev => ({
      ...prev,
      connected: false,
      baseUrl: apiService.getCurrentServerUrl(),
      lastCheck: new Date(),
    }))
  }

  return (
    <AppContext.Provider
      value={{
        selectedSite,
        setSelectedSite,
        sites,
        setSites,
        apiStatus,
        setApiStatus,
        isAuthenticated,
        currentUser,
        authChecked,
        login,
        logout,
      }}
    >
      {children}
    </AppContext.Provider>
  )
}

export const useAppContext = () => {
  const context = useContext(AppContext)
  if (!context) {
    throw new Error('useAppContext must be used inside AppProvider')
  }
  return context
}
