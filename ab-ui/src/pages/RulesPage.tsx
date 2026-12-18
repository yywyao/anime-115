import RulesPanel from '../components/RulesPanel'
import HelpTip from '../components/HelpTip'

export default function RulesPage() {
  return (
    <div className="page-shell">
      <header className="page-head">
        <div className="flex items-center gap-1">
          <h1 className="page-title">订阅规则</h1>
          <HelpTip topic="rules" />
        </div>
      </header>
      <RulesPanel />
    </div>
  )
}
