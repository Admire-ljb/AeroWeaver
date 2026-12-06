// Realistic side-view silhouettes for red-force ground nodes, drawn in the same
// inline-SVG language as the blue AircraftGlyph set (filled currentColor paths with
// a dark outline). 80×80 drawing composed as a <g>; TargetOverlay scales it to a
// constant on-screen size. Display asset only — geometry is not to scale and
// carries no telemetry meaning.
export default function TargetGlyph({ type }) {
  return <g className="target-glyph" fill="currentColor" stroke="#061a2b" strokeWidth="1.2" strokeLinejoin="round" strokeLinecap="round">
    {type === 'surveillance_radar' && <>
      {/* 预警雷达：大型抛物面天线（曲面 + 筋条）+ 馈源 + 转台 + 拖车 */}
      <path d="M14 44 Q14 12 46 10 L48 16 Q22 20 20 46 Z"/>
      <path d="M20 30 Q30 16 44 13" fill="none" strokeWidth="0.9"/>
      <path d="M17 37 Q28 22 46 16.5" fill="none" strokeWidth="0.9"/>
      <path d="M33 27 L44 34" fill="none" strokeWidth="1.6"/>
      <circle cx="45.5" cy="35" r="2.4"/>
      <path d="M38 36 L38 50 L30 50 L30 55 H46 V50 L42 50 L42 38 Z"/>
      <path d="M12 55 H64 L65 61 Q65 63.5 62 63.5 H15 Q12 63.5 12.5 60.5 Z"/>
      <circle cx="24" cy="63.5" r="5.6"/><circle cx="24" cy="63.5" r="2.2" fill="#061a2b" stroke="none"/>
      <circle cx="42" cy="63.5" r="5.6"/><circle cx="42" cy="63.5" r="2.2" fill="#061a2b" stroke="none"/>
      <circle cx="56" cy="63.5" r="5.6"/><circle cx="56" cy="63.5" r="2.2" fill="#061a2b" stroke="none"/>
    </>}
    {type === 'fire_control_radar' && <>
      {/* 火控雷达：倾斜照射天线阵（格栅）+ 馈源 + 基座 + 拖车 */}
      <g transform="rotate(24 34 28)">
        <path d="M22 12 H46 Q48 12 48 14 V44 Q48 46 46 46 H22 Q20 46 20 44 V14 Q20 12 22 12 Z"/>
        <path d="M26 16 V42 M34 16 V42 M42 16 V42" fill="none" strokeWidth="0.9"/>
        <path d="M20 22 H48 M20 30 H48 M20 38 H48" fill="none" strokeWidth="0.9"/>
      </g>
      <path d="M40 34 L48 42" fill="none" strokeWidth="1.6"/>
      <circle cx="49.5" cy="43.5" r="2.2"/>
      <path d="M28 44 L28 52 H44 L44 44 L40 46 H32 Z"/>
      <path d="M14 52 H58 L59 58.5 Q59 61 56 61 H17 Q14 61 14.5 58 Z"/>
      <circle cx="24" cy="61" r="5.4"/><circle cx="24" cy="61" r="2.1" fill="#061a2b" stroke="none"/>
      <circle cx="40" cy="61" r="5.4"/><circle cx="40" cy="61" r="2.1" fill="#061a2b" stroke="none"/>
      <circle cx="52" cy="61" r="5.4"/><circle cx="52" cy="61" r="2.1" fill="#061a2b" stroke="none"/>
    </>}
    {type === 'sam_launcher' && <>
      {/* SAM 发射单元：起竖四联装发射箱（仰角）+ 液压杆 + 卡车底盘 */}
      <g transform="rotate(-16 44 34)">
        <path d="M28 18 H58 Q60 18 60 20 V48 Q60 50 58 50 H28 Q26 50 26 48 V20 Q26 18 28 18 Z"/>
        <path d="M28 25.5 H60 M28 33 H60 M28 40.5 H60" fill="none" strokeWidth="1"/>
        <path d="M60 20 L66 23 60 26 Z"/>
      </g>
      <path d="M60 46 L69 54" fill="none" strokeWidth="3"/>
      <path d="M8 55 H71 L72 61 Q72 63.5 69 63.5 H11 Q8 63.5 8.5 60.5 Z"/>
      <path d="M8 55 V46 Q8 43.5 11 43.5 H23 Q24.5 43.5 24.5 45 V55 Z"/>
      <circle cx="17" cy="63.5" r="5.6"/><circle cx="17" cy="63.5" r="2.2" fill="#061a2b" stroke="none"/>
      <circle cx="34" cy="63.5" r="5.6"/><circle cx="34" cy="63.5" r="2.2" fill="#061a2b" stroke="none"/>
      <circle cx="52" cy="63.5" r="5.6"/><circle cx="52" cy="63.5" r="2.2" fill="#061a2b" stroke="none"/>
      <circle cx="64" cy="63.5" r="5.6"/><circle cx="64" cy="63.5" r="2.2" fill="#061a2b" stroke="none"/>
    </>}
    {type === 'command_post' && <>
      {/* 指挥所：通信方舱（舱门/舷窗）+ 鞭状天线 + 抛物面碟 + 驾驶室 */}
      <path d="M16 36 H52 Q54 36 54 38 V54 H14 V38 Q14 36 16 36 Z"/>
      <path d="M18 41 H36 V54 H18 Z M40 41 H50 V54 H40 Z" fill="#061a2b" stroke="none" opacity="0.55"/>
      <path d="M48 36 V16" fill="none" strokeWidth="1.6"/>
      <path d="M48 20 Q56 20 58 26 Q52 26 48 24 Z"/>
      <path d="M30 36 V28 Q30 24 26 24" fill="none" strokeWidth="1.1"/>
      <path d="M58 44 H66 L70 50 V54 H58 Z"/>
      <path d="M14 54 H70 L70.5 60 Q70.5 62.5 68 62.5 H16 Q13.5 62.5 14 60 Z"/>
      <circle cx="23" cy="62.5" r="5.4"/><circle cx="23" cy="62.5" r="2.1" fill="#061a2b" stroke="none"/>
      <circle cx="40" cy="62.5" r="5.4"/><circle cx="40" cy="62.5" r="2.1" fill="#061a2b" stroke="none"/>
      <circle cx="58" cy="62.5" r="5.4"/><circle cx="58" cy="62.5" r="2.1" fill="#061a2b" stroke="none"/>
    </>}
  </g>
}
