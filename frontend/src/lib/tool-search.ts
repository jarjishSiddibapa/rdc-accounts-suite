import type { ToolCatalogEntry } from '@/lib/toolsCatalog'

/** Tools whose name, category, company or description holds every word typed; matches in the name come first. */
export function searchTools<T extends ToolCatalogEntry>(tools: T[], query: string): T[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return tools
  return tools
    .map((tool, order) => {
      const name = tool.title.toLowerCase()
      const all = `${name} ${tool.category} ${tool.company} ${tool.description}`.toLowerCase()
      const found = words.every((word) => all.includes(word))
      return { tool, order, found, score: words.filter((word) => name.includes(word)).length }
    })
    .filter((hit) => hit.found)
    .sort((a, b) => b.score - a.score || a.order - b.order)
    .map((hit) => hit.tool)
}
