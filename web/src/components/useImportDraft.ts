import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import { useImportSessionStore } from '../stores/importSession'
import { useLibraryStore } from '../stores/library'
import { useModelStore } from '../stores/models'
import { ingestionForSubmission, ingestionRevisions } from '../domain/ingestion'

// Both host protocols share one library-scoped draft. The document API needs
// the full revision snapshot. Earlier hosts omit unused OCR revisions.
export function useImportDraft() {
  const library = useLibraryStore()
  const session = useImportSessionStore()
  const models = useModelStore()
  session.forLibrary(library.value.generation)
  const { sources, plan, selected, ingestion } = storeToRefs(session)
  const engine = computed(() =>
    ingestion.value.parser.enabled || ingestion.value.embedding.enabled ? 'profile' : 'store',
  )

  function requiredConfig(needsOCR: boolean) {
    const draft = ingestion.value
    return ingestionForSubmission(
      {
        ...draft,
        parser: { ...draft.parser, enabled: draft.parser.enabled && needsOCR },
      },
      models.services,
    )
  }

  function processing(needsOCR = true) {
    const config = ingestionForSubmission(ingestion.value, models.services)
    return {
      ingestion: JSON.parse(JSON.stringify(config)) as typeof config,
      service_revisions: ingestionRevisions(needsOCR ? config : requiredConfig(false), models.services),
    }
  }
  return { library, session, models, sources, plan, selected, ingestion, engine, requiredConfig, processing }
}
