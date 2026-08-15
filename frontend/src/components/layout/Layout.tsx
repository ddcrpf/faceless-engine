import { Outlet } from 'react-router-dom'
import SideNav from './SideNav'

export default function Layout() {
  return (
    <div className="flex h-screen bg-background">
      <SideNav />
      <div className="flex-1 flex flex-col overflow-hidden">
        {/* No padding here: each page owns its own gutter via p-margin-page. */}
        <main className="flex-1 overflow-y-auto">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
