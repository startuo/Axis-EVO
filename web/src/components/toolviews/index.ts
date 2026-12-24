import { createElement, type ReactElement } from 'react';
import type { Item } from '@axis/protocol';
import './toolviews.css';
import {
  describeToolAction,
  extractHostBadge,
  isSafeHttpsUrl,
  parseCommandData,
  parseWebFetchData,
  parseWebSearchData,
  type CommandMode,
  type CommandOutcomeState,
  type ParsedCommandData,
  type ParsedWebFetchData,
  type ParsedWebSearchData,
  type ToolActionDescriptor,
  type ToolCategory,
  type WebSearchResultItem,
} from './classifyTool';
import { WebSearchResult, type WebSearchResultProps } from './WebSearchResult';
import { WebFetchResult, type WebFetchResultProps } from './WebFetchResult';
import { CommandResult, type CommandResultProps } from './CommandResult';

export {
  describeToolAction,
  isSafeHttpsUrl,
  extractHostBadge,
  parseWebSearchData,
  parseWebFetchData,
  parseCommandData,
  WebSearchResult,
  WebFetchResult,
  CommandResult,
};

export type {
  ToolCategory,
  ToolActionDescriptor,
  WebSearchResultItem,
  ParsedWebSearchData,
  ParsedWebFetchData,
  CommandMode,
  CommandOutcomeState,
  ParsedCommandData,
  WebSearchResultProps,
  WebFetchResultProps,
  CommandResultProps,
};

export interface RichToolResultViewProps {
  call: Item;
  result?: Item;
}

/**
 * Renders a specialized tool result view for `web_search`, `web_fetch`, and
 * `run_command` when structured output is available. Returns `null` for other
 * tools or pure rejections without output so callers fall back to default `<pre>`.
 */
export function RichToolResultView({ call, result }: RichToolResultViewProps): ReactElement | null {
  const name = (call.tool ?? '').toLowerCase();
  const isRejected = call.status === 'rejected' || result?.status === 'rejected';
  const rawData = result?.data !== undefined ? result.data : call.data;

  if (name === 'web_search') {
    if (isRejected) return null;
    const parsed = parseWebSearchData(rawData);
    if (!parsed) return null;
    return createElement(WebSearchResult, { data: parsed });
  }

  if (name === 'web_fetch') {
    if (isRejected) return null;
    const parsed = parseWebFetchData(rawData);
    if (!parsed) return null;
    return createElement(WebFetchResult, { data: parsed });
  }

  if (name === 'run_command') {
    const parsed = parseCommandData(call, result);
    if (!parsed) return null;
    return createElement(CommandResult, { data: parsed });
  }

  return null;
}
