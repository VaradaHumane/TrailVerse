"use client"

import { useEffect, useRef } from "react"
import type { Map as LeafletMap } from "leaflet"
import "leaflet/dist/leaflet.css"

type Props = {
  trackPreview: [number, number][]
  startCoord?: { lat: number; lon: number } | null
  summitCoord?: { lat: number; lon: number } | null
}

export default function GpxRoutePreviewMap({ trackPreview, startCoord, summitCoord }: Props) {
  const containerRef = useRef<HTMLDivElement>(null)
  const mapRef = useRef<LeafletMap | null>(null)

  useEffect(() => {
    if (typeof window === "undefined" || !containerRef.current || trackPreview.length === 0) return

    let isMounted = true

    import("leaflet").then((L) => {
      if (!isMounted || !containerRef.current) return

      if (mapRef.current) {
        mapRef.current.remove()
        mapRef.current = null
      }

      const map = L.map(containerRef.current, {
        center: trackPreview[0],
        zoom: 12,
        zoomControl: true,
        attributionControl: false,
      })

      L.tileLayer(
        "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
        { maxZoom: 16 }
      ).addTo(map)

      const polyline = L.polyline(trackPreview, {
        color: "#10b981",
        weight: 4,
        opacity: 0.95,
      }).addTo(map)

      if (startCoord) {
        L.circleMarker([startCoord.lat, startCoord.lon], {
          radius: 6,
          color: "#ffffff",
          weight: 2,
          fillColor: "#34d399",
          fillOpacity: 1,
        })
          .bindTooltip("Start")
          .addTo(map)
      }

      if (summitCoord) {
        L.circleMarker([summitCoord.lat, summitCoord.lon], {
          radius: 7,
          color: "#ffffff",
          weight: 2,
          fillColor: "#f59e0b",
          fillOpacity: 1,
        })
          .bindTooltip("Peak / High Point")
          .addTo(map)
      }

      const bounds = polyline.getBounds()
      if (bounds.isValid()) {
        map.fitBounds(bounds, { padding: [24, 24], maxZoom: 14 })
      }

      mapRef.current = map
    })

    return () => {
      isMounted = false
      if (mapRef.current) {
        mapRef.current.remove()
        mapRef.current = null
      }
    }
  }, [trackPreview, startCoord, summitCoord])

  return (
    <div className="relative w-full h-44 rounded-xl overflow-hidden border border-white/10 bg-black">
      <div ref={containerRef} className="w-full h-full z-0" />
      <div className="absolute bottom-2 left-2 z-10 flex items-center gap-3 bg-black/75 backdrop-blur-sm border border-white/10 rounded-lg px-2.5 py-1 text-[10px] text-white/70">
        <span className="flex items-center gap-1">
          <span className="w-2 h-2 rounded-full bg-emerald-400 inline-block" /> Start
        </span>
        <span className="flex items-center gap-1">
          <span className="w-2 h-2 rounded-full bg-amber-400 inline-block" /> Peak
        </span>
      </div>
    </div>
  )
}
