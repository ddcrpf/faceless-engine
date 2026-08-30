// Only choices the production backend can actually honour.
//
// The recipe library, narrator, and caption treatment have no alternatives
// behind them today. Music is the one closed video-level override this draft
// can save: inherited, on, or off.

import GraphicEqOutlined from '@mui/icons-material/GraphicEqOutlined'
import MovieFilterOutlined from '@mui/icons-material/MovieFilterOutlined'
import MusicNoteOutlined from '@mui/icons-material/MusicNoteOutlined'
import SubtitlesOutlined from '@mui/icons-material/SubtitlesOutlined'
import {
  Card,
  CardContent,
  FormControlLabel,
  FormLabel,
  MenuItem,
  Radio,
  RadioGroup,
  Stack,
  Switch,
  TextField,
  Typography,
} from '@mui/material'
import type { ReactNode } from 'react'
import { useEffect } from 'react'
import type { DraftBrief, DraftOptions } from '../../lib/api'
import { languageLabel, presentationLabel, streamLabel } from './creatorText'

function Stated({ icon, title, children }: { icon: ReactNode; title: string; children: ReactNode }) {
  return (
    <Card variant="outlined">
      <CardContent>
        <Stack direction="row" spacing={1.5} sx={{ alignItems: 'flex-start' }}>
          {icon}
          <Stack spacing={0.5}>
            <Typography sx={{ fontWeight: 600 }}>{title}</Typography>
            {children}
          </Stack>
        </Stack>
      </CardContent>
    </Card>
  )
}

export function RecipeStep({
  brief,
  streamKey,
  options,
  onBrief,
  onStream,
  musicEnabled,
  onMusic,
}: {
  brief: DraftBrief
  streamKey: string | null
  options: DraftOptions
  onBrief: (change: Partial<DraftBrief>) => void
  onStream: (key: string) => void
  musicEnabled: boolean | null
  onMusic: (enabled: boolean | null) => void
}) {
  const recipes = options.recipes ?? []
  const onlyRecipe = recipes.length === 1 ? recipes[0] : null
  const streams = options.streams ?? []
  const onlyStream = streams.length === 1 ? streams[0] : null
  const presentations = options.captions?.script_presentations ?? []
  const musicOn = options.music?.enabled

  // With one executable recipe there is no choice to present, so the draft
  // simply records the one the system can make.
  useEffect(() => {
    if (onlyRecipe && brief.recipe_key !== onlyRecipe.key) onBrief({ recipe_key: onlyRecipe.key })
  }, [onlyRecipe, brief.recipe_key, onBrief])

  useEffect(() => {
    if (onlyStream && streamKey !== onlyStream.key) onStream(onlyStream.key)
  }, [onlyStream, streamKey, onStream])

  return (
    <Stack spacing={3}>
      <Stack spacing={0.5}>
        <Typography variant="h5">How this video gets made</Typography>
        <Typography variant="body2" color="text.secondary">
          The project supplies the defaults. Change what this video needs.
        </Typography>
      </Stack>

      {onlyRecipe ? (
        <Stated icon={<MovieFilterOutlined />} title={onlyRecipe.label ?? 'The current recipe'}>
          <Typography variant="body2" color="text.secondary">
            This is the only recipe the production system can make today, so this video uses it.
          </Typography>
        </Stated>
      ) : (
        <TextField
          select
          label="Recipe"
          value={brief.recipe_key ?? ''}
          onChange={event => onBrief({ recipe_key: event.target.value })}
          fullWidth
        >
          {recipes.map(recipe => (
            <MenuItem key={recipe.key} value={recipe.key}>
              {recipe.label ?? recipe.key}
            </MenuItem>
          ))}
        </TextField>
      )}

      {streams.length > 1 ? (
        <TextField
          select
          label="Destination"
          value={streamKey ?? ''}
          onChange={event => onStream(event.target.value)}
          fullWidth
        >
          {streams.map(stream => (
            <MenuItem key={stream.key} value={stream.key}>
              {streamLabel(stream.key)}
            </MenuItem>
          ))}
        </TextField>
      ) : (
        <Stated icon={<MovieFilterOutlined />} title="Destination">
          <Typography variant="body2" color="text.secondary">
            {streams.length === 1
              ? `${streamLabel(streams[0].key)} is the only format this project has switched on.`
              : 'No destination format is switched on for this project yet.'}
          </Typography>
        </Stated>
      )}

      <TextField
        select
        label="Language"
        value={brief.language_pack ?? ''}
        onChange={event => onBrief({ language_pack: event.target.value as DraftBrief['language_pack'] })}
        fullWidth
        helperText="Writing, narration, captions, and review all follow this choice."
      >
        {(options.language_packs ?? []).map(pack => (
          <MenuItem key={pack.key} value={pack.key}>
            {pack.label ?? languageLabel(pack.key)}
          </MenuItem>
        ))}
      </TextField>

      <TextField
        label="Narrator register"
        value={brief.register ?? ''}
        onChange={event => onBrief({ register: event.target.value })}
        fullWidth
        helperText="How the narration should sound to this audience."
      />

      {presentations.length > 0 ? (
        <TextField
          select
          label="Caption script"
          value={brief.script_presentation ?? ''}
          onChange={event =>
            onBrief({ script_presentation: event.target.value as DraftBrief['script_presentation'] })
          }
          fullWidth
        >
          {presentations.map(item => (
            <MenuItem key={item} value={item}>
              {presentationLabel(item)}
            </MenuItem>
          ))}
        </TextField>
      ) : null}

      <TextField
        label="Target length in seconds"
        type="number"
        value={brief.target_duration_s ?? ''}
        onChange={event =>
          onBrief({ target_duration_s: event.target.value === '' ? null : Number(event.target.value) })
        }
        fullWidth
      />

      <FormControlLabel
        control={
          <Switch
            checked={brief.hook_enabled === true}
            onChange={event => onBrief({ hook_enabled: event.target.checked })}
          />
        }
        label="Open with a hook"
      />

      <Stated icon={<GraphicEqOutlined />} title="Narrator">
        <Typography variant="body2" color="text.secondary">
          {(options.narrator?.language_packs ?? []).length > 0
            ? `Inherited from the project. It can narrate ${(options.narrator?.language_packs ?? [])
                .map(languageLabel)
                .join(' and ')}.`
            : 'Inherited from the project.'}
        </Typography>
        <Typography variant="body2" color="text.secondary">
          There is no second narrator to pick from yet, so this video uses the project's.
        </Typography>
      </Stated>

      <Stated icon={<SubtitlesOutlined />} title="Captions">
        <Typography variant="body2" color="text.secondary">
          The caption treatment is inherited from the project. Only the script above is chosen per
          video.
        </Typography>
      </Stated>

      <Stated icon={<MusicNoteOutlined />} title="Music">
        {options.music?.can_toggle ? (
          <>
            <FormLabel component="legend" sx={{ mt: 0.5 }}>
              Background music for this video
            </FormLabel>
            <RadioGroup
              row
              value={musicEnabled === null ? 'inherit' : musicEnabled ? 'on' : 'off'}
              onChange={event =>
                onMusic(
                  event.target.value === 'inherit' ? null : event.target.value === 'on',
                )
              }
            >
              <FormControlLabel
                value="inherit"
                control={<Radio />}
                label={`Use project setting${musicOn === undefined ? '' : musicOn ? ' (on)' : ' (off)'}`}
              />
              <FormControlLabel value="on" control={<Radio />} label="On" />
              <FormControlLabel value="off" control={<Radio />} label="Off" />
            </RadioGroup>
          </>
        ) : (
          <Typography variant="body2" color="text.secondary">
            {musicOn === undefined
              ? 'Background music is inherited from the project.'
              : musicOn
                ? "Background music is on, inherited from the project's settings."
                : "Background music is off, inherited from the project's settings."}
          </Typography>
        )}
      </Stated>
    </Stack>
  )
}
