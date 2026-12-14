// src/screens/HomeScreen.tsx
import React, { useCallback, useEffect, useState } from 'react'
import { View, Text, StyleSheet, TouchableOpacity, ScrollView, Alert, AppState } from 'react-native'
import { Ionicons } from '@expo/vector-icons'
import { useFocusEffect } from '@react-navigation/native'
import { useAppContext } from '../context/AppContext'
import { apiService, RejectedScan } from '../services/api'
import { colors, radius } from '../theme/colors'

const fmtDateHeure = (iso: string): string => {
  const d = new Date(iso)
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString('fr-FR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
}

const HomeScreen = ({ navigation }: any) => {
  const { apiStatus, selectedSite, currentUser } = useAppContext()
  const [currentTime, setCurrentTime] = useState(new Date())
  const [pending, setPending] = useState({ mine: 0, others: 0 })
  const [rejected, setRejected] = useState<RejectedScan[]>([])
  const [showRejected, setShowRejected] = useState(false)
  const [syncing, setSyncing] = useState(false)

  const refreshQueue = useCallback(async () => {
    try {
      setPending(await apiService.getPendingScanSummary())
      setRejected(await apiService.getRejectedScans())
    } catch {
      // Lecture AsyncStorage : rien d'utile à afficher en cas d'échec.
    }
  }, [])

  // Rejeu de la file hors ligne. Aucune API de connectivité (netinfo /
  // expo-network) n'est dans les dépendances : on rejoue à l'affichage de
  // l'accueil, au retour de l'app au premier plan et sur demande. Chaque
  // nouveau scan rejoue aussi la file avant d'être envoyé.
  const syncNow = useCallback(async () => {
    setSyncing(true)
    try {
      await apiService.syncPendingScans()
    } catch {
      // Les échecs laissent les scans en file ; rien à signaler ici.
    } finally {
      setSyncing(false)
      refreshQueue()
    }
  }, [refreshQueue])

  useFocusEffect(useCallback(() => {
    refreshQueue()
    syncNow()
  }, [refreshQueue, syncNow]))

  useEffect(() => {
    const subscription = AppState.addEventListener('change', (state) => {
      if (state === 'active') syncNow()
    })
    return () => subscription.remove()
  }, [syncNow])

  const handleClearRejected = () => {
    Alert.alert(
      'Effacer la liste',
      'Retirer ces scans rejetés de la liste ? Pensez à régulariser ces pointages auprès du responsable avant.',
      [
        { text: 'Annuler', style: 'cancel' },
        {
          text: 'Effacer',
          style: 'destructive',
          onPress: async () => {
            await apiService.clearRejectedScans()
            setShowRejected(false)
            refreshQueue()
          },
        },
      ],
    )
  }

  useEffect(() => {
    const timer = setInterval(() => setCurrentTime(new Date()), 1000)
    return () => clearInterval(timer)
  }, [])

  const handleSitePress = () => navigation.navigate('SiteSelectionScreen')
  const handleScanPress = () => {
    if (!selectedSite) {
      navigation.navigate('SiteSelectionScreen')
      return
    }
    navigation.navigate('Scan')
  }
  const handleHistoryPress = () => navigation.navigate('History')

  return (
    <View style={styles.container}>

      {/* Status API */}
      <View style={[styles.card, styles.statusCard]}>
        <View style={[styles.statusDot, { backgroundColor: apiStatus.connected ? colors.green : colors.red }]} />
        <Text style={styles.statusText}>
          {apiStatus.connected ? 'Connecté à l\'API' : 'Déconnecté'}
        </Text>
      </View>

      {/* File hors ligne : scans en attente et scans rejetés au rejeu */}
      {(pending.mine > 0 || pending.others > 0) && (
        <TouchableOpacity style={[styles.card, styles.queueCard]} onPress={syncNow} disabled={syncing}>
          <Ionicons name="cloud-upload-outline" size={20} color={colors.amberText} />
          <View style={{ flex: 1, marginLeft: 10 }}>
            <Text style={styles.queueTitle}>
              {pending.mine} scan{pending.mine !== 1 ? 's' : ''} en attente d'envoi
            </Text>
            {pending.others > 0 && (
              <Text style={styles.queueSub}>
                + {pending.others} d'un autre opérateur (envoyés à sa reconnexion)
              </Text>
            )}
          </View>
          <Text style={styles.queueAction}>{syncing ? 'Envoi…' : 'Envoyer'}</Text>
        </TouchableOpacity>
      )}

      {rejected.length > 0 && (
        <View style={[styles.card, styles.rejectedCard]}>
          <TouchableOpacity style={styles.rejectedHeader} onPress={() => setShowRejected(v => !v)}>
            <Ionicons name="alert-circle-outline" size={20} color={colors.redText} />
            <Text style={styles.rejectedTitle}>
              {rejected.length} scan{rejected.length !== 1 ? 's' : ''} hors ligne rejeté{rejected.length !== 1 ? 's' : ''}
            </Text>
            <Ionicons name={showRejected ? 'chevron-up' : 'chevron-down'} size={18} color={colors.redText} />
          </TouchableOpacity>
          {showRejected && (
            <View style={styles.rejectedList}>
              <ScrollView style={{ maxHeight: 220 }} nestedScrollEnabled>
                {rejected.map(item => (
                  <View key={item.client_event_id} style={styles.rejectedItem}>
                    <Text style={styles.rejectedItemTitle}>
                      {item.matricule} · {fmtDateHeure(item.captured_at)} · {item.mode === 'night' ? 'Nuit' : 'Jour'}
                    </Text>
                    <Text style={styles.rejectedItemMsg}>{item.message}</Text>
                  </View>
                ))}
              </ScrollView>
              <TouchableOpacity onPress={handleClearRejected} style={styles.rejectedClear}>
                <Text style={styles.rejectedClearText}>Effacer la liste</Text>
              </TouchableOpacity>
            </View>
          )}
        </View>
      )}

      {/* Site sélectionné */}
      <TouchableOpacity style={[styles.card, styles.siteCard]} onPress={handleSitePress}>
        <Ionicons name="location-outline" size={22} color={colors.inkMuted} />
        <View style={{ flex: 1, marginLeft: 12 }}>
          <Text style={styles.siteLabel}>Site actuel</Text>
          <Text style={styles.siteText}>
            {selectedSite ? selectedSite.nom : 'Aucun site sélectionné'}
          </Text>
        </View>
        <Ionicons name="chevron-forward" size={20} color={colors.inkMuted} />
      </TouchableOpacity>

      {/* Horloge */}
      <View style={[styles.card, styles.clockCard]}>
        <Text style={styles.clockText}>{currentTime.toLocaleTimeString()}</Text>
        <Text style={styles.clockDate}>
          {currentTime.toLocaleDateString('fr-FR', { weekday: 'long', day: 'numeric', month: 'long' })}
        </Text>
      </View>

      {/* Actions */}
      <View style={styles.actionsContainer}>
        <TouchableOpacity style={[styles.actionButton, styles.scanButton]} onPress={handleScanPress}>
          <Ionicons name="qr-code-outline" size={30} color={colors.white} />
          <Text style={styles.actionText}>Scanner</Text>
        </TouchableOpacity>

        {currentUser?.is_staff && (
          <TouchableOpacity style={[styles.actionButton, styles.historyButton]} onPress={handleHistoryPress}>
            <Ionicons name="reader-outline" size={30} color={colors.ink} />
            <Text style={[styles.actionText, { color: colors.ink }]}>Historique</Text>
          </TouchableOpacity>
        )}
      </View>

    </View>
  )
}

export default HomeScreen

const styles = StyleSheet.create({
  container: {
    flex: 1,
    padding: 20,
    backgroundColor: colors.surface,
  },

  // Cards
  card: {
    flexDirection: 'row',
    alignItems: 'center',
    padding: 16,
    borderRadius: radius.lg,
    backgroundColor: colors.white,
    marginBottom: 12,
    shadowColor: '#000',
    shadowOpacity: 0.05,
    shadowOffset: { width: 0, height: 2 },
    shadowRadius: 8,
    elevation: 2,
  },

  // Status
  statusCard: {},
  statusDot: {
    width: 10,
    height: 10,
    borderRadius: 5,
  },
  statusText: {
    marginLeft: 10,
    fontSize: 14,
    fontWeight: '500',
    color: colors.inkMuted,
  },

  // File hors ligne
  queueCard: { backgroundColor: colors.amberDim },
  queueTitle: { fontSize: 14, fontWeight: '600', color: colors.amberText },
  queueSub: { fontSize: 12, color: colors.inkMuted, marginTop: 2 },
  queueAction: { fontSize: 13, fontWeight: '600', color: colors.amberText, marginLeft: 8 },
  rejectedCard: { flexDirection: 'column', alignItems: 'stretch', backgroundColor: colors.redDim },
  rejectedHeader: { flexDirection: 'row', alignItems: 'center', gap: 10 },
  rejectedTitle: { flex: 1, fontSize: 14, fontWeight: '600', color: colors.redText },
  rejectedList: { marginTop: 10 },
  rejectedItem: { paddingVertical: 8, borderTopWidth: 1, borderTopColor: colors.line },
  rejectedItemTitle: { fontSize: 13, fontWeight: '600', color: colors.ink },
  rejectedItemMsg: { fontSize: 12, color: colors.inkSoft, marginTop: 2 },
  rejectedClear: { alignSelf: 'flex-end', paddingTop: 8 },
  rejectedClearText: { fontSize: 13, fontWeight: '600', color: colors.redText },

  // Site
  siteCard: { justifyContent: 'space-between' },
  siteLabel: { fontSize: 11, color: colors.inkMuted, fontWeight: '500', textTransform: 'uppercase', letterSpacing: 0.5 },
  siteText: { fontSize: 16, fontWeight: '600', color: colors.ink, marginTop: 2 },

  // Horloge
  clockCard: {
    flexDirection: 'column',
    alignItems: 'flex-start',
    paddingVertical: 20,
  },
  clockText: {
    fontSize: 38,
    fontWeight: '300',
    color: colors.ink,
    letterSpacing: 1,
  },
  clockDate: {
    fontSize: 13,
    color: colors.inkMuted,
    marginTop: 4,
    textTransform: 'capitalize',
  },

  // Actions
  actionsContainer: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    marginTop: 8,
    gap: 12,
  },
  actionButton: {
    flex: 1,
    borderRadius: radius.lg,
    paddingVertical: 28,
    alignItems: 'center',
    justifyContent: 'center',
  },
  scanButton: {
    backgroundColor: colors.ink,
  },
  historyButton: {
    backgroundColor: colors.white,
    shadowColor: '#000',
    shadowOpacity: 0.05,
    shadowOffset: { width: 0, height: 2 },
    shadowRadius: 8,
    elevation: 2,
  },
  actionText: {
    marginTop: 10,
    color: colors.white,
    fontSize: 15,
    fontWeight: '600',
  },
})
