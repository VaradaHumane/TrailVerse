"use client"

import { useState, useEffect, useMemo, useRef } from "react"
import dynamic from "next/dynamic"
import {
  X,
  Check,
  Upload,
  FileText,
  Compass,
  Mountain,
  Award,
  Loader2,
  AlertTriangle,
  Lock,
  Sparkles,
} from "lucide-react"
import TrekSearch from "./TrekSearch"
import {
  analyzeGpxFile,
  logTrek,
  type GpxAnalyzeResponse,
  type PointsBreakdown,
  type Trek,
} from "@/lib/api"

const GpxRoutePreviewMap = dynamic(() => import("./GpxRoutePreviewMap"), {
  ssr: false,
  loading: () => (
    <div className="w-full h-44 rounded-xl bg-black border border-white/10 flex items-center justify-center text-white/40 text-xs animate-pulse">
      Loading route map...
    </div>
  ),
})

type Props = {
  username: string
  onClose: () => void
  onSuccess: () => void
}

type LogMode = "gpx" | "manual"

function estimateDifficultyAndPoints(
  distanceKm: number,
  elevationM: number,
  elevationGainM = 0,
  explicitDifficulty?: string
): { difficulty: "Easy" | "Medium" | "Hard"; points: number; breakdown: PointsBreakdown } {
  const dist = Math.max(0, distanceKm || 0)
  const elev = elevationM || 0
  const gain = elevationGainM || 0

  let difficulty: "Easy" | "Medium" | "Hard" = "Easy"
  if (explicitDifficulty === "Easy" || explicitDifficulty === "Medium" || explicitDifficulty === "Hard") {
    difficulty = explicitDifficulty
  } else if (explicitDifficulty === "Moderate") {
    difficulty = "Medium"
  } else if (elev >= 3000 || gain >= 1000 || dist >= 15) {
    difficulty = "Hard"
  } else if (elev >= 1200 || gain >= 450 || dist >= 8) {
    difficulty = "Medium"
  }

  const base = difficulty === "Hard" ? 30 : difficulty === "Medium" ? 20 : 10
  const altitude_bonus = elev >= 4500 ? 30 : elev >= 3000 ? 20 : elev >= 1500 ? 10 : 0
  const distance_bonus = dist >= 30 ? 25 : dist >= 15 ? 15 : dist >= 10 ? 5 : 0
  const gain_bonus = gain >= 1500 ? 10 : gain >= 800 ? 5 : 0

  return {
    difficulty,
    points: base + altitude_bonus + distance_bonus + gain_bonus,
    breakdown: { base, altitude_bonus, distance_bonus, gain_bonus },
  }
}

export default function LogTrekModal({ username, onClose, onSuccess }: Props) {
  const [mode, setMode] = useState<LogMode>("gpx")

  // GPX State
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [dragActive, setDragActive] = useState(false)
  const [selectedFileName, setSelectedFileName] = useState("")
  const [analyzingGpx, setAnalyzingGpx] = useState(false)
  const [gpxPreview, setGpxPreview] = useState<GpxAnalyzeResponse | null>(null)
  const [gpxForm, setGpxForm] = useState({
    trek_name: "",
    location: "",
    date: new Date().toISOString().split("T")[0],
    duration_mins: "",
    review: "",
  })

  // Manual State
  const [selectedCuratedTrek, setSelectedCuratedTrek] = useState<Trek | null>(null)
  const [manualForm, setManualForm] = useState({
    trek_name: "",
    location: "",
    distance_km: "",
    elevation_m: "",
    elevation_gain_m: "",
    date: new Date().toISOString().split("T")[0],
    duration_mins: "",
    review: "",
  })

  // Shared Submit State
  const [loading, setLoading] = useState(false)
  const [success, setSuccess] = useState(false)
  const [error, setError] = useState("")
  const [loggedSummary, setLoggedSummary] = useState<{
    points: number
    breakdown?: PointsBreakdown
    isPrivate: boolean
    difficulty: string
  } | null>(null)

  useEffect(() => {
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose()
    }
    window.addEventListener("keydown", handleKey)
    return () => window.removeEventListener("keydown", handleKey)
  }, [onClose])

  const isCustomManualTrail = !selectedCuratedTrek?.id

  const manualScoringPreview = useMemo(() => {
    const dist = selectedCuratedTrek?.id
      ? selectedCuratedTrek.distance_km
      : parseFloat(manualForm.distance_km) || 0
    const elev = selectedCuratedTrek?.id
      ? selectedCuratedTrek.elevation_m || 0
      : parseInt(manualForm.elevation_m, 10) || 0
    const gain = parseInt(manualForm.elevation_gain_m, 10) || 0
    return estimateDifficultyAndPoints(dist, elev, gain, selectedCuratedTrek?.difficulty)
  }, [selectedCuratedTrek, manualForm.distance_km, manualForm.elevation_m, manualForm.elevation_gain_m])

  const handleGpxFile = async (file: File) => {
    if (!file.name.toLowerCase().endsWith(".gpx")) {
      setError("Please upload a valid .gpx file exported from Strava, Garmin, AllTrails, etc.")
      return
    }

    setError("")
    setSelectedFileName(file.name)
    setAnalyzingGpx(true)
    setGpxPreview(null)

    try {
      const res = await analyzeGpxFile(file, username)
      setGpxPreview(res)
      setGpxForm({
        trek_name: res.suggested_name || res.analysis.name || file.name.replace(/\.gpx$/i, ""),
        location: res.suggested_location || res.suggested_state || "Global",
        date: res.analysis.date || new Date().toISOString().split("T")[0],
        duration_mins: String(res.analysis.moving_mins || res.analysis.elapsed_mins || 60),
        review: "",
      })
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to analyze GPX file")
    } finally {
      setAnalyzingGpx(false)
    }
  }

  const handleTrekSelect = (trek: Trek) => {
    if (trek.id) {
      setSelectedCuratedTrek(trek)
      setManualForm((prev) => ({
        ...prev,
        trek_name: trek.name,
        location: trek.location || trek.state || "",
        distance_km: String(trek.distance_km ?? ""),
        elevation_m: String(trek.elevation_m ?? ""),
      }))
    } else {
      setSelectedCuratedTrek(null)
      setManualForm((prev) => ({
        ...prev,
        trek_name: trek.name,
      }))
    }
    setError("")
  }

  const handleSubmit = async () => {
    setError("")

    if (mode === "gpx") {
      if (!gpxPreview) {
        setError("Please upload and analyze a .gpx file first.")
        return
      }
      if (gpxPreview.already_logged) {
        setError("This GPX track has already been logged to your profile.")
        return
      }
      const dur = parseInt(gpxForm.duration_mins, 10)
      if (!gpxForm.trek_name.trim() || !gpxForm.date || !dur || dur <= 0) {
        setError("Please verify the trek name, date, and duration.")
        return
      }

      setLoading(true)
      try {
        const res = await logTrek({
          username,
          trek_name: gpxForm.trek_name.trim(),
          date: gpxForm.date,
          duration_mins: dur,
          moving_mins: gpxPreview.analysis.moving_mins,
          review: gpxForm.review,
          lat: gpxPreview.analysis.summit_coord.lat,
          lon: gpxPreview.analysis.summit_coord.lon,
          distance_km: gpxPreview.analysis.distance_km,
          elevation_m: gpxPreview.analysis.max_elevation_m,
          elevation_gain_m: gpxPreview.analysis.elevation_gain_m,
          difficulty: gpxPreview.analysis.difficulty,
          location: gpxForm.location.trim() || gpxPreview.suggested_location || gpxPreview.suggested_state,
          state: gpxPreview.suggested_state || "Global",
          log_source: "gpx",
          gpx_hash: gpxPreview.analysis.gpx_hash,
          track_preview: gpxPreview.analysis.track_preview,
        })

        setLoggedSummary({
          points: res.points_earned,
          breakdown: res.points_breakdown,
          isPrivate: res.is_private_trail,
          difficulty: res.difficulty,
        })
        setSuccess(true)
        setTimeout(() => {
          onSuccess()
          onClose()
        }, 2000)
      } catch (err: unknown) {
        setError(err instanceof Error ? err.message : "Failed to log GPX trek")
      } finally {
        setLoading(false)
      }
      return
    }

    // Manual mode submission
    const dur = parseInt(manualForm.duration_mins, 10)
    if (!manualForm.trek_name.trim() || !manualForm.date || !dur || dur <= 0) {
      setError("Please fill in trek name, date, and valid duration (minutes).")
      return
    }

    const dist = selectedCuratedTrek?.id
      ? selectedCuratedTrek.distance_km
      : parseFloat(manualForm.distance_km)
    const elev = selectedCuratedTrek?.id
      ? selectedCuratedTrek.elevation_m
      : parseInt(manualForm.elevation_m, 10)

    if (isCustomManualTrail && (Number.isNaN(dist) || dist <= 0 || elev === null || Number.isNaN(elev) || elev < 0)) {
      setError("For custom/private treks, please enter valid distance (km) and max elevation (m).")
      return
    }

    setLoading(true)
    try {
      const res = await logTrek({
        username,
        trek_name: manualForm.trek_name.trim(),
        date: manualForm.date,
        duration_mins: dur,
        review: manualForm.review,
        lat: selectedCuratedTrek?.lat ?? null,
        lon: selectedCuratedTrek?.lon ?? null,
        distance_km: dist || null,
        elevation_m: elev ?? null,
        elevation_gain_m: manualForm.elevation_gain_m ? parseInt(manualForm.elevation_gain_m, 10) : null,
        location: manualForm.location.trim() || selectedCuratedTrek?.location || null,
        state: selectedCuratedTrek?.state || (isCustomManualTrail ? "Global" : "Maharashtra"),
        log_source: "manual",
      })

      setLoggedSummary({
        points: res.points_earned,
        breakdown: res.points_breakdown,
        isPrivate: res.is_private_trail,
        difficulty: res.difficulty,
      })
      setSuccess(true)
      setTimeout(() => {
        onSuccess()
        onClose()
      }, 2000)
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to log trek")
    } finally {
      setLoading(false)
    }
  }

  return (
    <div
      className="fixed inset-0 bg-black/80 backdrop-blur-sm z-50 flex items-center justify-center px-4 py-6 overflow-y-auto"
      onClick={onClose}
    >
      <div
        className="bg-zinc-900 border border-white/10 rounded-2xl p-6 w-full max-w-xl relative max-h-[92vh] overflow-y-auto shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <button
          onClick={onClose}
          aria-label="Close modal"
          className="absolute top-4 right-4 text-white/40 hover:text-white transition-colors p-1"
        >
          <X className="w-5 h-5" />
        </button>

        <h2 className="text-white text-xl font-bold mb-1">Log a Trek</h2>
        <p className="text-white/40 text-sm mb-5">
          Upload a GPX file from Strava/Garmin for instant telemetry analysis or enter details manually.
        </p>

        {success && loggedSummary ? (
          <div className="text-center py-8 space-y-3">
            <div className="w-16 h-16 bg-emerald-500/20 rounded-full flex items-center justify-center mx-auto">
              <Check className="w-8 h-8 text-emerald-400" />
            </div>
            <p className="text-white font-semibold text-lg">Trek logged!</p>
            <p className="text-emerald-400 font-extrabold text-3xl">+{loggedSummary.points} points</p>
            {loggedSummary.breakdown && (
              <p className="text-white/50 text-xs">
                Base ({loggedSummary.difficulty}): {loggedSummary.breakdown.base}
                {loggedSummary.breakdown.altitude_bonus > 0 && ` · Altitude +${loggedSummary.breakdown.altitude_bonus}`}
                {loggedSummary.breakdown.distance_bonus > 0 && ` · Distance +${loggedSummary.breakdown.distance_bonus}`}
                {loggedSummary.breakdown.gain_bonus > 0 && ` · Gain +${loggedSummary.breakdown.gain_bonus}`}
              </p>
            )}
            <p className="text-white/40 text-xs">
              {loggedSummary.isPrivate ? "Saved privately to your profile history." : "Saved & linked to verified trail record."} Updating dashboard...
            </p>
          </div>
        ) : (
          <div className="space-y-5">
            {/* Dual-Mode Switcher */}
            <div className="grid grid-cols-2 gap-2 bg-black/60 border border-white/10 p-1 rounded-xl">
              <button
                type="button"
                onClick={() => {
                  setMode("gpx")
                  setError("")
                }}
                className={`flex items-center justify-center gap-2 py-2 px-3 rounded-lg text-xs sm:text-sm font-semibold transition-all ${
                  mode === "gpx"
                    ? "bg-emerald-500 text-white shadow-md shadow-emerald-500/25"
                    : "text-white/60 hover:text-white"
                }`}
              >
                <Upload className="w-4 h-4" />
                <span>Upload GPX</span>
              </button>

              <button
                type="button"
                onClick={() => {
                  setMode("manual")
                  setError("")
                }}
                className={`flex items-center justify-center gap-2 py-2 px-3 rounded-lg text-xs sm:text-sm font-semibold transition-all ${
                  mode === "manual"
                    ? "bg-emerald-500 text-white shadow-md shadow-emerald-500/25"
                    : "text-white/60 hover:text-white"
                }`}
              >
                <FileText className="w-4 h-4" />
                <span>Manual Details</span>
              </button>
            </div>

            {mode === "gpx" ? (
              <div className="space-y-4">
                {/* GPX Drag & Drop Area */}
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".gpx,application/gpx+xml"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0]
                    if (f) handleGpxFile(f)
                  }}
                />

                <div
                  onDragOver={(e) => {
                    e.preventDefault()
                    setDragActive(true)
                  }}
                  onDragLeave={() => setDragActive(false)}
                  onDrop={(e) => {
                    e.preventDefault()
                    setDragActive(false)
                    const f = e.dataTransfer.files?.[0]
                    if (f) handleGpxFile(f)
                  }}
                  onClick={() => fileInputRef.current?.click()}
                  className={`border-2 border-dashed rounded-xl p-5 text-center cursor-pointer transition-all ${
                    dragActive
                      ? "border-emerald-400 bg-emerald-500/10"
                      : "border-white/15 bg-black/50 hover:border-emerald-500/50"
                  }`}
                >
                  {analyzingGpx ? (
                    <div className="flex flex-col items-center gap-2 py-2">
                      <Loader2 className="w-7 h-7 text-emerald-400 animate-spin" />
                      <p className="text-white text-sm font-medium">Analyzing GPS track & elevation telemetry...</p>
                    </div>
                  ) : (
                    <div className="flex flex-col items-center gap-1.5">
                      <Upload className="w-6 h-6 text-emerald-400" />
                      <p className="text-white text-sm font-medium">
                        {selectedFileName ? `Selected: ${selectedFileName}` : "Drop your .gpx file here or click to browse"}
                      </p>
                      <p className="text-white/40 text-xs">
                        Supports Strava, Garmin, AllTrails, Wikiloc & GPS watch exports (max 10 MB)
                      </p>
                    </div>
                  )}
                </div>

                {/* GPX Parsed Preview & Editable Fields */}
                {gpxPreview && (
                  <div className="space-y-4 animate-in fade-in">
                    {/* Match / Private Badge */}
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                      {gpxPreview.matched_trek ? (
                        <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-emerald-500/15 border border-emerald-500/30 text-emerald-300 font-semibold">
                          <Compass className="w-3.5 h-3.5" />
                          Matched Catalog Trail: {gpxPreview.matched_trek.name}
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-amber-500/15 border border-amber-500/30 text-amber-300 font-semibold">
                          <Lock className="w-3.5 h-3.5" />
                          Private Profile Trail (kept on your profile only)
                        </span>
                      )}

                      <span className="text-white/50">
                        {gpxPreview.analysis.point_count} GPS pts · {gpxPreview.analysis.elevation_source === "open-meteo-dem" ? "DEM Elevation" : "GPX Elevation"}
                      </span>
                    </div>

                    {gpxPreview.already_logged && (
                      <div className="bg-red-500/10 border border-red-500/30 rounded-xl p-3 text-xs text-red-300 flex items-center gap-2">
                        <AlertTriangle className="w-4 h-4 shrink-0" />
                        <span>This exact GPX track has already been logged to your profile.</span>
                      </div>
                    )}

                    {/* Route Mini-Map */}
                    {gpxPreview.analysis.track_preview.length >= 2 && (
                      <GpxRoutePreviewMap
                        trackPreview={gpxPreview.analysis.track_preview}
                        startCoord={gpxPreview.analysis.start_coord}
                        summitCoord={gpxPreview.analysis.summit_coord}
                      />
                    )}

                    {/* Telemetry Metrics Strip */}
                    <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-center">
                      <div className="bg-black/60 border border-white/10 rounded-xl p-2.5">
                        <span className="text-[10px] text-white/40 uppercase block">Distance</span>
                        <span className="text-sm font-bold text-white">{gpxPreview.analysis.distance_km} km</span>
                      </div>
                      <div className="bg-black/60 border border-white/10 rounded-xl p-2.5">
                        <span className="text-[10px] text-white/40 uppercase block">Elev. Gain</span>
                        <span className="text-sm font-bold text-emerald-400">+{gpxPreview.analysis.elevation_gain_m}m</span>
                      </div>
                      <div className="bg-black/60 border border-white/10 rounded-xl p-2.5">
                        <span className="text-[10px] text-white/40 uppercase block">Max Alt.</span>
                        <span className="text-sm font-bold text-white">{gpxPreview.analysis.max_elevation_m}m</span>
                      </div>
                      <div className="bg-black/60 border border-white/10 rounded-xl p-2.5">
                        <span className="text-[10px] text-white/40 uppercase block">Reward</span>
                        <span className="text-sm font-bold text-amber-300">
                          {gpxPreview.analysis.difficulty} · +{gpxPreview.analysis.points_earned} pts
                        </span>
                      </div>
                    </div>

                    {/* Editable Fields Derived from GPX */}
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                      <div>
                        <label className="block text-white/70 text-xs mb-1.5">Trail / Summit Name *</label>
                        <input
                          type="text"
                          value={gpxForm.trek_name}
                          onChange={(e) => setGpxForm({ ...gpxForm, trek_name: e.target.value })}
                          className="w-full bg-black border border-white/10 rounded-xl px-3.5 py-2.5 text-sm text-white focus:outline-none focus:border-emerald-500"
                        />
                      </div>
                      <div>
                        <label className="block text-white/70 text-xs mb-1.5">Location / Region</label>
                        <input
                          type="text"
                          value={gpxForm.location}
                          onChange={(e) => setGpxForm({ ...gpxForm, location: e.target.value })}
                          className="w-full bg-black border border-white/10 rounded-xl px-3.5 py-2.5 text-sm text-white focus:outline-none focus:border-emerald-500"
                        />
                      </div>
                      <div>
                        <label className="block text-white/70 text-xs mb-1.5">Date *</label>
                        <input
                          type="date"
                          value={gpxForm.date}
                          onChange={(e) => setGpxForm({ ...gpxForm, date: e.target.value })}
                          className="w-full bg-black border border-white/10 rounded-xl px-3.5 py-2.5 text-sm text-white focus:outline-none focus:border-emerald-500"
                        />
                      </div>
                      <div>
                        <label className="block text-white/70 text-xs mb-1.5">
                          Moving Duration (mins) *{" "}
                          {gpxPreview.analysis.elapsed_mins !== gpxPreview.analysis.moving_mins && (
                            <span className="text-white/40">(Elapsed: {gpxPreview.analysis.elapsed_mins}m)</span>
                          )}
                        </label>
                        <input
                          type="number"
                          min="1"
                          value={gpxForm.duration_mins}
                          onChange={(e) => setGpxForm({ ...gpxForm, duration_mins: e.target.value })}
                          className="w-full bg-black border border-white/10 rounded-xl px-3.5 py-2.5 text-sm text-white focus:outline-none focus:border-emerald-500"
                        />
                      </div>
                    </div>

                    <div>
                      <label className="block text-white/70 text-xs mb-1.5">
                        Trail Notes / Review <span className="text-white/30">(optional)</span>
                      </label>
                      <textarea
                        rows={2}
                        value={gpxForm.review}
                        onChange={(e) => setGpxForm({ ...gpxForm, review: e.target.value })}
                        placeholder="Trail conditions, summit weather, highlights..."
                        className="w-full bg-black border border-white/10 rounded-xl px-3.5 py-2.5 text-sm text-white placeholder-white/25 focus:outline-none focus:border-emerald-500 resize-none"
                      />
                    </div>
                  </div>
                )}
              </div>
            ) : (
              /* Tab 2: Detailed Manual Entry */
              <div className="space-y-4">
                <div>
                  <label className="block text-white/70 text-xs mb-1.5">
                    Trek Name * <span className="text-white/40">(pick from catalog or type any custom trail)</span>
                  </label>
                  <TrekSearch
                    onSelect={handleTrekSelect}
                    onQueryChange={(q) => {
                      setSelectedCuratedTrek(null)
                      setManualForm((prev) => ({ ...prev, trek_name: q }))
                    }}
                  />
                </div>

                {/* Extra detail fields shown when logging a custom/private trail */}
                {isCustomManualTrail && manualForm.trek_name.trim() && (
                  <div className="bg-black/40 border border-white/10 rounded-xl p-3.5 space-y-3">
                    <div className="flex items-center justify-between text-xs">
                      <span className="text-amber-300 font-semibold flex items-center gap-1.5">
                        <Lock className="w-3.5 h-3.5" />
                        Private Profile Trail Details
                      </span>
                      <span className="text-emerald-400 font-semibold">
                        {manualScoringPreview.difficulty} · +{manualScoringPreview.points} pts
                      </span>
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                      <div className="sm:col-span-2">
                        <label className="block text-white/60 text-[11px] mb-1">Location / Region</label>
                        <input
                          type="text"
                          value={manualForm.location}
                          onChange={(e) => setManualForm({ ...manualForm, location: e.target.value })}
                          placeholder="e.g. Sankri, Uttarakhand or Northern Zone, Tanzania"
                          className="w-full bg-black border border-white/10 rounded-xl px-3 py-2 text-sm text-white placeholder-white/25 focus:outline-none focus:border-emerald-500"
                        />
                      </div>
                      <div>
                        <label className="block text-white/60 text-[11px] mb-1">Distance (km) *</label>
                        <input
                          type="number"
                          step="0.1"
                          min="0.1"
                          value={manualForm.distance_km}
                          onChange={(e) => setManualForm({ ...manualForm, distance_km: e.target.value })}
                          placeholder="e.g. 18.5"
                          className="w-full bg-black border border-white/10 rounded-xl px-3 py-2 text-sm text-white placeholder-white/25 focus:outline-none focus:border-emerald-500"
                        />
                      </div>
                      <div>
                        <label className="block text-white/60 text-[11px] mb-1">Max Elevation (m) *</label>
                        <input
                          type="number"
                          min="0"
                          value={manualForm.elevation_m}
                          onChange={(e) => setManualForm({ ...manualForm, elevation_m: e.target.value })}
                          placeholder="e.g. 3810"
                          className="w-full bg-black border border-white/10 rounded-xl px-3 py-2 text-sm text-white placeholder-white/25 focus:outline-none focus:border-emerald-500"
                        />
                      </div>
                      <div className="sm:col-span-2">
                        <label className="block text-white/60 text-[11px] mb-1">
                          Total Elevation Gain (m) <span className="text-white/30">(optional)</span>
                        </label>
                        <input
                          type="number"
                          min="0"
                          value={manualForm.elevation_gain_m}
                          onChange={(e) => setManualForm({ ...manualForm, elevation_gain_m: e.target.value })}
                          placeholder="e.g. 1250"
                          className="w-full bg-black border border-white/10 rounded-xl px-3 py-2 text-sm text-white placeholder-white/25 focus:outline-none focus:border-emerald-500"
                        />
                      </div>
                    </div>
                  </div>
                )}

                {selectedCuratedTrek?.id && (
                  <div className="flex items-center justify-between text-xs bg-emerald-500/10 border border-emerald-500/20 rounded-xl px-3.5 py-2.5 text-emerald-300">
                    <span className="flex items-center gap-1.5 font-medium">
                      <Mountain className="w-3.5 h-3.5" />
                      {selectedCuratedTrek.distance_km} km · {selectedCuratedTrek.elevation_m || 0}m
                    </span>
                    <span className="font-bold">
                      {manualScoringPreview.difficulty} · +{manualScoringPreview.points} pts
                    </span>
                  </div>
                )}

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block text-white/70 text-xs mb-1.5">Date *</label>
                    <input
                      type="date"
                      value={manualForm.date}
                      onChange={(e) => setManualForm({ ...manualForm, date: e.target.value })}
                      className="w-full bg-black border border-white/10 rounded-xl px-3.5 py-2.5 text-sm text-white focus:outline-none focus:border-emerald-500"
                    />
                  </div>
                  <div>
                    <label className="block text-white/70 text-xs mb-1.5">Duration (minutes) *</label>
                    <input
                      type="number"
                      min="1"
                      value={manualForm.duration_mins}
                      onChange={(e) => setManualForm({ ...manualForm, duration_mins: e.target.value })}
                      placeholder="e.g. 210"
                      className="w-full bg-black border border-white/10 rounded-xl px-3.5 py-2.5 text-sm text-white placeholder-white/25 focus:outline-none focus:border-emerald-500"
                    />
                  </div>
                </div>

                <div>
                  <label className="block text-white/70 text-xs mb-1.5">
                    Review <span className="text-white/30">(optional)</span>
                  </label>
                  <textarea
                    rows={3}
                    value={manualForm.review}
                    onChange={(e) => setManualForm({ ...manualForm, review: e.target.value })}
                    placeholder="How was the trek?"
                    className="w-full bg-black border border-white/10 rounded-xl px-3.5 py-2.5 text-sm text-white placeholder-white/25 focus:outline-none focus:border-emerald-500 resize-none"
                  />
                </div>
              </div>
            )}

            {error && <p className="text-red-400 text-xs font-medium">{error}</p>}

            <button
              type="button"
              onClick={handleSubmit}
              disabled={loading || analyzingGpx || (mode === "gpx" && (!gpxPreview || gpxPreview.already_logged))}
              className="w-full bg-emerald-500 hover:bg-emerald-400 disabled:bg-emerald-500/35 disabled:cursor-not-allowed text-white font-semibold py-3 rounded-xl transition-colors flex items-center justify-center gap-2"
            >
              {loading ? (
                <>
                  <Loader2 className="w-4 h-4 animate-spin" />
                  <span>Logging trek...</span>
                </>
              ) : mode === "gpx" ? (
                <>
                  <Sparkles className="w-4 h-4" />
                  <span>Confirm & Log GPX Trek</span>
                </>
              ) : (
                <>
                  <Award className="w-4 h-4" />
                  <span>Log Trek</span>
                </>
              )}
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
