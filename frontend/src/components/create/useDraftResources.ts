import { useCallback, useEffect, useState } from 'react'
import { api } from '../../lib/api'
import type {
  AddReferenceBody,
  DraftReference,
  InternalExperimentAuthorization,
  ProductionDraft,
  ReferenceUse,
} from '../../lib/api'
import { operationKey } from './creatorText'

export function useDraftResources(
  draft: ProductionDraft | null,
  setDraft: (draft: ProductionDraft) => void,
) {
  const [references, setReferences] = useState<DraftReference[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [experiment, setExperiment] = useState<InternalExperimentAuthorization | null>(null)
  const [experimentUnavailable, setExperimentUnavailable] = useState(false)

  useEffect(() => {
    const id = draft?.id
    if (!id) return
    let current = true
    setReferences([])
    setExperiment(null)
    setExperimentUnavailable(false)
    void api
      .listReferences(id)
      .then(result => {
        if (!current) return
        setReferences(existing => {
          const merged = new Map(result.references.map(reference => [reference.id, reference]))
          for (const reference of existing) merged.set(reference.id, reference)
          return [...merged.values()]
        })
      })
      .catch(() => {
        if (current) setError('Saved references could not be loaded.')
      })
    void api
      .internalExperiment(id)
      .then(result => {
        if (current) setExperiment(result.internal_experiment)
      })
      .catch(() => {
        if (current) setExperimentUnavailable(true)
      })
    return () => {
      current = false
    }
  }, [draft?.id])

  const add = useCallback(
    (body: Omit<AddReferenceBody, 'expected_revision'>) => {
      if (!draft) return
      setBusy(true)
      setError(null)
      void api
        .addReference(draft.id, { ...body, expected_revision: draft.revision }, operationKey())
        .then(result => {
          setReferences(current => [...current, result.reference])
          setDraft({ ...draft, revision: result.draft_revision })
        })
        .catch(() => setError('This reference could not be saved. Nothing was changed.'))
        .finally(() => setBusy(false))
    },
    [draft, setDraft],
  )

  const upload = useCallback(
    (file: File, intendedUse: ReferenceUse) => {
      if (!draft) return
      const form = new FormData()
      form.append('file', file)
      form.append('expected_revision', String(draft.revision))
      form.append('intended_use', intendedUse)
      setBusy(true)
      setError(null)
      void api
        .uploadReference(draft.id, form, operationKey())
        .then(result => {
          setReferences(current => [...current, result.reference])
          setDraft({ ...draft, revision: result.draft_revision })
        })
        .catch(() => setError('This file could not be saved. Nothing was changed.'))
        .finally(() => setBusy(false))
    },
    [draft, setDraft],
  )

  const remove = useCallback(
    (reference: DraftReference) => {
      if (!draft) return
      setBusy(true)
      setError(null)
      void api
        .removeReference(draft.id, reference.id, draft.revision, operationKey())
        .then(result => {
          setReferences(current => current.filter(item => item.id !== reference.id))
          setDraft({ ...draft, revision: result.draft_revision })
        })
        .catch(() => setError('This reference could not be removed.'))
        .finally(() => setBusy(false))
    },
    [draft, setDraft],
  )

  return {
    references,
    busy,
    error,
    experiment,
    experimentUnavailable,
    add,
    upload,
    remove,
  }
}
