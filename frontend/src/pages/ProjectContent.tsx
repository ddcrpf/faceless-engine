// The production a brief started.
//
// Only what the API actually returns: the creator's title, the stage in
// creator language, the account it publishes to, what it has cost so far, and
// whether it is waiting for a person.

import AccountCircleOutlined from '@mui/icons-material/AccountCircleOutlined'
import PaidOutlined from '@mui/icons-material/PaidOutlined'
import TimelineOutlined from '@mui/icons-material/TimelineOutlined'
import {
  Alert,
  Box,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  Stack,
  Typography,
} from '@mui/material'
import type { ReactNode } from 'react'
import { useCallback, useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { money, productionStatus } from '../components/create/creatorText'
import { ProjectWorkspaceShell } from '../components/project/ProjectWorkspaceShell'
import { ProductionAuthorizationPanel } from '../components/create/ProductionAuthorizationPanel'
import { api } from '../lib/api'
import type { ProductionDetail, Project } from '../lib/api'

function Fact({ icon, label, children }: { icon: ReactNode; label: string; children: ReactNode }) {
  return (
    <Card variant="outlined" sx={{ flex: '1 1 220px' }}>
      <CardContent>
        <Stack spacing={1}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
            {icon}
            <Typography variant="body2" color="text.secondary">
              {label}
            </Typography>
          </Stack>
          {children}
        </Stack>
      </CardContent>
    </Card>
  )
}

export default function ProjectContent() {
  const { projectId, itemId } = useParams<{ projectId: string; itemId: string }>()
  const [project, setProject] = useState<Project | null>(null)
  const [production, setProduction] = useState<ProductionDetail | null>(null)
  const [projectFailed, setProjectFailed] = useState(false)
  const [productionFailed, setProductionFailed] = useState(false)

  useEffect(() => {
    if (projectId) void api.project(projectId).then(setProject).catch(() => setProjectFailed(true))
  }, [projectId])
  const loadProduction = useCallback(async () => {
    if (!itemId) return
    try {
      const next = await api.production(itemId)
      setProduction(next)
      setProductionFailed(false)
    } catch {
      setProductionFailed(true)
    }
  }, [itemId])
  useEffect(() => {
    void loadProduction()
  }, [loadProduction])

  if (projectFailed) {
    return (
      <Box sx={{ p: 6 }}>
        <Alert severity="error">This project could not be loaded.</Alert>
      </Box>
    )
  }
  if (!project) {
    return (
      <Box sx={{ p: 6, textAlign: 'center' }}>
        <CircularProgress aria-label="Opening this project" />
      </Box>
    )
  }

  const identity = production?.destination.account_handle || production?.destination.account_id

  return (
    <ProjectWorkspaceShell project={project} active="workspace">
      {productionFailed || !production ? (
        productionFailed ? (
          <Alert severity="info">
            This production could not be opened. It may belong to another project, or it may not
            have come from a brief.
          </Alert>
        ) : (
          <Box sx={{ textAlign: 'center' }}>
            <CircularProgress aria-label="Opening this production" />
          </Box>
        )
      ) : (
        <Stack spacing={3}>
          <Stack spacing={1}>
            <Typography variant="h2">{production.title}</Typography>
            {production.attention_required ? (
              <Alert severity="warning">
                This production is waiting for a person before it can go further.
              </Alert>
            ) : null}
          </Stack>
          <ProductionAuthorizationPanel
            production={production}
            onChanged={loadProduction}
          />
          <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 2 }}>
            <Fact icon={<TimelineOutlined />} label="Stage">
              <Chip
                label={productionStatus(production.status)}
                color={production.attention_required ? 'warning' : 'default'}
              />
            </Fact>
            <Fact icon={<AccountCircleOutlined />} label="Publishing to">
              <Typography>{identity || 'Account connection required'}</Typography>
            </Fact>
            <Fact icon={<PaidOutlined />} label="Spent so far">
              <Typography sx={{ fontVariantNumeric: 'tabular-nums' }}>
                {money(production.incurred_cost_cents, 'USD')}
              </Typography>
            </Fact>
          </Box>
          <Typography variant="body2" color="text.secondary">
            Started from a brief you wrote in this project.
          </Typography>
        </Stack>
      )}
    </ProjectWorkspaceShell>
  )
}
