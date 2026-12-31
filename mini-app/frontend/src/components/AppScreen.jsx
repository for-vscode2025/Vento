import { Link } from 'react-router-dom'

// iOS-style app screen wrapper: frosted "← Bosh ekran" back bar + content
export default function AppScreen({ children, title }) {
  return (
    <div className="app-screen">
      <div className="ios-backbar glass-sm">
        <Link to="/" className="ios-back-btn">← Bosh ekran</Link>
        {title && <span className="ios-back-title">{title}</span>}
      </div>
      <div className="app-screen-body">
        {children}
      </div>
    </div>
  )
}
