import AnalyticsOutlined from '@mui/icons-material/AnalyticsOutlined'
import DashboardOutlined from '@mui/icons-material/DashboardOutlined'
import DescriptionOutlined from '@mui/icons-material/DescriptionOutlined'
import FactCheckOutlined from '@mui/icons-material/FactCheckOutlined'
import FolderOutlined from '@mui/icons-material/FolderOutlined'
import Logout from '@mui/icons-material/Logout'
import MenuBookOutlined from '@mui/icons-material/MenuBookOutlined'
import MonitorHeartOutlined from '@mui/icons-material/MonitorHeartOutlined'
import SettingsOutlined from '@mui/icons-material/SettingsOutlined'
import { AppBar, Box, Button, Chip, Container, Drawer, IconButton, List, ListItemButton, ListItemIcon, ListItemText, Stack, Toolbar, Typography, useMediaQuery } from '@mui/material'
import type { ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import type { Project } from '../../lib/api'
import { api } from '../../lib/api'

export type WorkspaceNavKey = 'overview' | 'planner' | 'composer' | 'workspace' | 'analytics' | 'settings' | 'references'

const width = 256

export function ProjectWorkspaceShell({ project, active, children }: { project: Project; active: WorkspaceNavKey; children: ReactNode }) {
  const navigate = useNavigate()
  const mobile = useMediaQuery('(max-width:900px)')
  const identity = project.connection?.account_handle || project.connection?.account_id
  const nav = [
    ['overview', 'Project overview', <DashboardOutlined />, `/p/${project.id}`],
    ['planner', 'Content planner', <DescriptionOutlined />, `/p/${project.id}/planner`],
    ['composer', 'Content composer', <DescriptionOutlined />, `/p/${project.id}/composer`],
    ['analytics', 'Analytics', <AnalyticsOutlined />, `/p/${project.id}/analytics`],
    ['references', 'References', <MenuBookOutlined />, `/p/${project.id}/references`],
    ['settings', 'Creative settings', <SettingsOutlined />, `/p/${project.id}/settings`],
    ['gates', 'Global review queue', <FactCheckOutlined />, '/approvals'],
    ['channels', 'Channel settings', <FolderOutlined />, '/channels'],
  ] as const
  const drawer = <Box sx={{ width }}><Toolbar><Typography variant="h6">Product</Typography></Toolbar><List>{nav.map(([key, label, icon, to]) => <ListItemButton key={key} selected={key === active} onClick={() => navigate(to)}><ListItemIcon>{icon}</ListItemIcon><ListItemText primary={label} /></ListItemButton>)}</List></Box>
  async function signOut() { try { await api.logout() } finally { navigate('/login', { replace: true }) } }
  return <Box sx={{ minHeight: '100vh', bgcolor: 'background.default' }}><AppBar position="fixed" color="transparent" elevation={0} sx={{ borderBottom: 1, borderColor: 'divider', backdropFilter: 'blur(10px)' }}><Toolbar><Typography variant="h6" sx={{ flexGrow: 1 }}>{project.display_name}</Typography>{identity ? <Chip size="small" label={identity} color={project.connection?.status === 'connected' ? 'success' : 'warning'} /> : <Chip size="small" label="Account connection required" color="warning" />}<IconButton component={Link} to="/system-health" aria-label="System health"><MonitorHeartOutlined /></IconButton><Button startIcon={<Logout />} onClick={() => void signOut()}>Sign out</Button></Toolbar></AppBar><Toolbar />{mobile ? <Drawer variant="temporary" open={false}>{drawer}</Drawer> : <Drawer variant="permanent" sx={{ '& .MuiDrawer-paper': { width, boxSizing: 'border-box', top: 64 } }}>{drawer}</Drawer>}<Box component="main" sx={{ ml: mobile ? 0 : `${width}px`, py: 4 }}><Container maxWidth="lg"><Stack spacing={3}><Button component={Link} to="/" size="small" sx={{ alignSelf: 'flex-start' }}>All projects</Button>{children}</Stack></Container></Box></Box>
}
