import Google from '@mui/icons-material/Google'
import { Box, Button, Container, Paper, Stack, Typography } from '@mui/material'

export default function Login() {
  return <Box sx={{ minHeight: '100vh', display: 'grid', placeItems: 'center', bgcolor: 'background.default', p: 3 }}><Container maxWidth="sm"><Paper variant="outlined" sx={{ p: { xs: 3, sm: 5 } }}><Stack spacing={3}><Typography variant="overline" color="text.secondary">Faceless Engine · Private beta</Typography><Typography variant="h2">A production desk for invited creators.</Typography><Typography color="text.secondary">Access is invitation-only. Sign in with the Google account that received project membership.</Typography><Button href="/api/auth/google/start" variant="contained" size="large" startIcon={<Google />}>Continue with Google</Button><Typography variant="body2" color="text.secondary">One Instagram or YouTube account belongs to each project. Publishing always remains behind an explicit review gate.</Typography></Stack></Paper></Container></Box>
}
