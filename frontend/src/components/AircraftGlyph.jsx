// Stylized map symbols inspired by WZ-7, FL300A and J-16 silhouettes.
// Display assets: the nose points up (north) unless a telemetry heading (compass
// degrees, clockwise) is provided — e.g. the mission map rotates it with the aircraft.
export default function AircraftGlyph({ role, heading, className = '' }) {
  if (!['isr', 'arm', 'striker'].includes(role)) return null
  return <svg className={'aircraft-glyph ' + className} viewBox="0 0 80 80" aria-hidden="true" focusable="false"
    style={Number.isFinite(heading) ? { transform: `rotate(${heading}deg)` } : undefined}>
    <g fill="currentColor" stroke="#061a2b" strokeWidth="1.2" strokeLinejoin="round" strokeLinecap="round">
      {role === 'isr' && <>
        <path d="M37 25 4 47 4 51 37 36Z M43 25 76 47 76 51 43 36Z"/>
        <path d="M36 60 4 49 4 53 36 66Z M44 60 76 49 76 53 44 66Z"/>
        <path d="M40 5C37 9 36 16 36 23L35 54 37 70 43 70 45 54 44 23C44 16 43 9 40 5Z"/>
        <path d="M37 57 29 71 36 68 40 62 44 68 51 71 43 57Z"/>
        <path className="aircraft-detail" d="M39 15Q40 12 41 15L42 24 38 24Z"/>
      </>}
      {role === 'arm' && <>
        <path d="M36 26 8 57 8 64 34 57 46 57 72 64 72 57 44 26Z"/>
        <path d="M8 57 8 66 12 65 13 54Z M72 57 72 66 68 65 67 54Z"/>
        <path d="M40 8C34 8 33 16 34 25L35 56 37 67 43 67 45 56 46 25C47 16 46 8 40 8Z"/>
        <path d="M26 70H54" stroke="currentColor" strokeWidth="3"/>
        <path d="M40 66V74" stroke="currentColor" strokeWidth="3"/>
        <path className="aircraft-detail" d="M36 20Q40 17 44 20L44 24 36 24Z"/>
      </>}
      {role === 'striker' && <>
        <path d="M40 3 43 17 44 27 49 36 75 52 74 59 51 53 51 60 65 71 63 75 49 70 48 76 42 76 41 66 39 66 38 76 32 76 31 70 17 75 15 71 29 60 29 53 6 59 5 52 31 36 36 27 37 17Z"/>
        <path d="M30 45 35 43 36 71 30 71Z M50 45 45 43 44 71 50 71Z"/>
        <path d="M30 55 25 65 27 70 33 62Z M50 55 55 65 53 70 47 62Z"/>
        <path className="aircraft-detail" d="M40 18C37 22 37 28 40 32 43 28 43 22 40 18Z"/>
        <path className="aircraft-detail" d="M31 71H36V75H31Z M44 71H49V75H44Z"/>
      </>}
    </g>
  </svg>
}
