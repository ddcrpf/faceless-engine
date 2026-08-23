import { Outlet } from 'react-router-dom'
import SideNav from './SideNav'

export default function Layout() {
  return (
    <div className="desk-shell flex min-h-screen bg-background">
      <SideNav />
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {/* No padding here: each page owns its own gutter via p-margin-page. */}
        <main className="flex-1 overflow-y-auto">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
