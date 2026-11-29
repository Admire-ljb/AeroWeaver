import MotionMarker from './MotionMarker'

export default function HoverUavMarker({ uavId, onPreview, children, ...props }) {
  return <MotionMarker {...props}
    onPointerEnter={(event) => {
      if (event.pointerType !== 'touch') onPreview(uavId)
    }}
    onPointerLeave={() => onPreview(null)}
    onPointerCancel={() => onPreview(null)}
    onFocus={(event) => {
      if (event.currentTarget.matches(':focus-visible')) onPreview(uavId)
    }}
    onBlur={() => onPreview(null)}
    onKeyDown={(event) => {
      if (event.key === 'Escape') {
        onPreview(null)
        event.stopPropagation()
      }
    }}
  >{children}</MotionMarker>
}
