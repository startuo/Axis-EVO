import { describe, expect, it, vi, afterEach } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Globe, Search, Terminal } from 'lucide-react';
import type { Item } from '@axis/protocol';
import {
  CommandResult,
  RichToolResultView,
  WebFetchResult,
  WebSearchResult,
  describeToolAction,
  extractHostBadge,
  isSafeHttpsUrl,
  parseCommandData,
  parseWebFetchData,
  parseWebSearchData,
} from '../index';

function makeToolCall(overrides: Partial<Item> = {}): Item {
  return {
    id: 'item_1',
    sessionId: 'sess_1',
    seq: 1,
    kind: 'tool_call',
    createdAt: '2026-12-24T00:00:00Z',
    callId: 'call_1',
    tool: 'read_file',
    status: 'success',
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('describeToolAction classification and priority', () => {
  it('classifies web_search as web before workspace search even if toolKind is search', () => {
    const desc = describeToolAction(
      makeToolCall({
        tool: 'web_search',
        toolKind: 'search',
        args: { query: 'Axis-Evo release notes' },
      }),
    );
    expect(desc.category).toBe('web');
    expect(desc.verb).toBe('联网检索');
    expect(desc.icon).toBe(Globe);
    expect(desc.target).toBe('Axis-Evo release notes');
  });

  it('classifies web_fetch as web with 抓取网页', () => {
    const desc = describeToolAction(
      makeToolCall({
        tool: 'web_fetch',
        toolKind: 'web',
        args: { url: 'https://example.com/guide' },
      }),
    );
    expect(desc.category).toBe('web');
    expect(desc.verb).toBe('抓取网页');
    expect(desc.icon).toBe(Globe);
    expect(desc.target).toBe('https://example.com/guide');
  });

  it('classifies browser tools as web with 观察页面', () => {
    const desc = describeToolAction(
      makeToolCall({
        tool: 'browser_snapshot',
        toolKind: 'browser',
      }),
    );
    expect(desc.category).toBe('web');
    expect(desc.verb).toBe('观察页面');
    expect(desc.icon).toBe(Globe);
  });

  it('keeps workspace search under search category', () => {
    const desc = describeToolAction(
      makeToolCall({
        tool: 'search',
        toolKind: 'search',
        args: { query: 'ToolActivityGroup' },
      }),
    );
    expect(desc.category).toBe('search');
    expect(desc.verb).toBe('检索');
    expect(desc.icon).toBe(Search);
    expect(desc.target).toBe('ToolActivityGroup');
  });

  it('classifies run_command under shell category with argv summary', () => {
    const desc = describeToolAction(
      makeToolCall({
        tool: 'run_command',
        toolKind: 'shell',
        args: { argv: ['pytest', '-q', 'tests/test_web.py'] },
      }),
    );
    expect(desc.category).toBe('shell');
    expect(desc.verb).toBe('运行');
    expect(desc.icon).toBe(Terminal);
    expect(desc.target).toBe('pytest -q tests/test_web.py');
  });
});

describe('isSafeHttpsUrl and extractHostBadge', () => {
  it('allows valid https URLs and normalizes them', () => {
    expect(isSafeHttpsUrl('https://www.example.com/docs?q=1')).toBe(
      'https://www.example.com/docs?q=1',
    );
    expect(extractHostBadge('https://www.example.com/docs?q=1')).toBe('example.com');
    expect(extractHostBadge('https://docs.python.org/3/')).toBe('docs.python.org');
  });

  it('blocks javascript:, http:, data:, blank, and invalid URLs', () => {
    expect(isSafeHttpsUrl('javascript:alert(1)')).toBeNull();
    expect(isSafeHttpsUrl('JAVASCRIPT:void(0)')).toBeNull();
    expect(isSafeHttpsUrl('http://example.com/insecure')).toBeNull();
    expect(isSafeHttpsUrl('data:text/html,<h1>hi</h1>')).toBeNull();
    expect(isSafeHttpsUrl('   ')).toBeNull();
    expect(isSafeHttpsUrl('not a url')).toBeNull();
    expect(isSafeHttpsUrl(null)).toBeNull();
    expect(isSafeHttpsUrl(undefined)).toBeNull();
  });
});

describe('WebSearchResult', () => {
  it('renders source cards, host badges, engine badge, and untrusted label', () => {
    const parsed = parseWebSearchData({
      query: 'vitest jsdom',
      engine: 'duckduckgo',
      resultCount: 2,
      filteredByAllowedDomains: false,
      trust: 'UNTRUSTED_WEB_CONTENT',
      results: [
        {
          title: 'Vitest Testing Guide',
          url: 'https://www.vitest.dev/guide/',
          snippet: 'Fast unit test framework powered by Vite.',
        },
        {
          title: 'Unsafe Link Item',
          url: 'javascript:alert(1)',
          snippet: 'Should render as plain text only.',
        },
      ],
    });
    expect(parsed).not.toBeNull();

    render(<WebSearchResult data={parsed!} />);

    expect(screen.getByText('vitest jsdom')).toBeInTheDocument();
    expect(screen.getByText('DuckDuckGo')).toBeInTheDocument();
    expect(screen.getByText('2 条结果')).toBeInTheDocument();
    expect(screen.getByText('外部不可信材料')).toBeInTheDocument();

    const safeLink = screen.getByRole('link', { name: 'Vitest Testing Guide' });
    expect(safeLink).toHaveAttribute('href', 'https://www.vitest.dev/guide/');
    expect(safeLink).toHaveAttribute('target', '_blank');
    expect(safeLink).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByText('vitest.dev')).toBeInTheDocument();

    expect(screen.getByText('Unsafe Link Item')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Unsafe Link Item' })).toBeNull();
  });

  it('shows empty state when no results are returned', () => {
    const parsed = parseWebSearchData({
      query: 'no-match-query',
      engine: 'bing',
      resultCount: 0,
      results: [],
    });
    render(<WebSearchResult data={parsed!} />);
    expect(screen.getByText('Bing')).toBeInTheDocument();
    expect(screen.getByText('未检索到匹配的公开网页结果')).toBeInTheDocument();
  });
});

describe('WebFetchResult', () => {
  it('collapses body by default and toggles expand/collapse on click', () => {
    const parsed = parseWebFetchData({
      url: 'https://www.example.com/article',
      finalUrl: 'https://www.example.com/article',
      statusCode: 200,
      contentType: 'text/html',
      title: 'Example Engineering Article',
      content: 'Paragraph one.\n<b>literal tags stay escaped</b>',
      totalChars: 45,
      truncated: true,
      trust: 'UNTRUSTED_WEB_CONTENT',
    });
    expect(parsed).not.toBeNull();

    render(<WebFetchResult data={parsed!} />);

    expect(screen.getByText('Example Engineering Article')).toBeInTheDocument();
    expect(screen.getByText('外部不可信材料')).toBeInTheDocument();
    expect(screen.getByText('已截断')).toBeInTheDocument();

    const link = screen.getByRole('link', { name: 'https://www.example.com/article' });
    expect(link).toHaveAttribute('href', 'https://www.example.com/article');

    expect(screen.queryByText(/literal tags stay escaped/)).toBeNull();

    const toggleBtn = screen.getByRole('button', { name: '展开正文' });
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(toggleBtn);
    expect(screen.getByRole('button', { name: '收起正文' })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText(/<b>literal tags stay escaped<\/b>/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '收起正文' }));
    expect(screen.queryByText(/literal tags stay escaped/)).toBeNull();
  });

  it('does not render a clickable link for non-https URLs and falls back to host when title is empty', () => {
    const insecure = parseWebFetchData({
      url: 'http://insecure.local/page',
      finalUrl: 'http://insecure.local/page',
      title: 'Insecure',
      content: 'plain text',
      totalChars: 10,
    });
    const { rerender } = render(<WebFetchResult data={insecure!} />);
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.getByText('http://insecure.local/page')).toBeInTheDocument();

    const untitled = parseWebFetchData({
      url: 'https://www.docs.python.org/3/',
      finalUrl: 'https://www.docs.python.org/3/',
      title: '',
      content: 'Python documentation',
      totalChars: 20,
    });
    rerender(<WebFetchResult data={untitled!} />);
    expect(screen.getAllByText('docs.python.org').length).toBeGreaterThanOrEqual(1);
  });
});

describe('CommandResult', () => {
  it('renders exit 0, non-zero exit, and UNKNOWN badges cleanly', () => {
    const okData = parseCommandData(
      makeToolCall({
        tool: 'run_command',
        args: { argv: ['echo', 'hello'] },
        data: {
          status: 'SUCCESS',
          exitCode: 0,
          stdout: 'hello\n',
          mode: 'docker',
          durationMs: 120,
        },
      }),
    );
    const { rerender } = render(<CommandResult data={okData!} />);
    expect(screen.getByText('Docker 容器')).toBeInTheDocument();
    expect(screen.getByText('exit 0')).toHaveClass('tv-badge-success');
    expect(screen.getByText('不可信命令输出')).toBeInTheDocument();
    expect(screen.getByText('120ms')).toBeInTheDocument();

    const failData = parseCommandData(
      makeToolCall({
        tool: 'run_command',
        status: 'failed',
        args: { argv: ['pytest', '-q'] },
        data: {
          status: 'SUCCESS',
          exitCode: 2,
          stdout: '1 failed\n',
          stderr: 'AssertionError: mismatch\n',
          mode: 'host',
          outputTruncated: true,
        },
      }),
    );
    rerender(<CommandResult data={failData!} />);
    expect(screen.getByText('本机受控')).toBeInTheDocument();
    expect(screen.getByText('exit 2')).toHaveClass('tv-badge-danger');
    expect(screen.getByText('STDERR')).toBeInTheDocument();
    expect(screen.getByText('AssertionError: mismatch')).toBeInTheDocument();
    expect(screen.getByText('输出超出上限，已截断')).toBeInTheDocument();

    const unknownData = parseCommandData(
      makeToolCall({
        tool: 'run_command',
        status: 'unknown',
        args: { argv: ['sleep', '999'] },
        data: {
          status: 'UNKNOWN',
          exitCode: null,
          stdout: 'partial log\n',
          mode: 'docker',
        },
      }),
    );
    rerender(<CommandResult data={unknownData!} />);
    expect(screen.getByText('UNKNOWN')).toHaveClass('tv-badge-warn');
  });

  it('folds output over 40 lines by default and expands/collapses on click', () => {
    const lines = Array.from({ length: 55 }, (_, i) => `output-line-${i + 1}`);
    const data = parseCommandData(
      makeToolCall({
        tool: 'run_command',
        data: {
          status: 'SUCCESS',
          exitCode: 0,
          stdout: lines.join('\n'),
          argv: ['cat', 'log.txt'],
          mode: 'docker',
        },
      }),
    );
    render(<CommandResult data={data!} />);

    expect(screen.getByText(/output-line-40/)).toBeInTheDocument();
    expect(screen.queryByText(/output-line-41/)).toBeNull();

    const expandBtn = screen.getByRole('button', { name: '展开全部 55 行' });
    fireEvent.click(expandBtn);

    expect(screen.getByText(/output-line-55/)).toBeInTheDocument();
    const collapseBtn = screen.getByRole('button', { name: '收起输出' });
    fireEvent.click(collapseBtn);
    expect(screen.queryByText(/output-line-41/)).toBeNull();
  });

  it('copies output via navigator.clipboard and handles clipboard failure gracefully', async () => {
    const writeText = vi.fn().mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error('denied'));
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });

    const data = parseCommandData(
      makeToolCall({
        tool: 'run_command',
        data: {
          status: 'SUCCESS',
          exitCode: 0,
          stdout: 'all tests passed',
          argv: ['npm', 'test'],
          mode: 'host',
        },
      }),
    );
    render(<CommandResult data={data!} />);

    fireEvent.click(screen.getByRole('button', { name: '复制输出' }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('all tests passed');
      expect(screen.getByText('已复制')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: '复制输出' }));
    await waitFor(() => {
      expect(screen.getByText('复制失败')).toBeInTheDocument();
    });
  });

  it('supports paired tool_call and separate tool_result items as well as running output', () => {
    const runningCall = makeToolCall({
      tool: 'run_command',
      status: 'running',
      args: { argv: ['vitest', 'run'] },
      output: 'collecting tests...',
    });
    const runningData = parseCommandData(runningCall);
    const { rerender } = render(<CommandResult data={runningData!} />);
    expect(screen.getByText('运行中')).toHaveClass('tv-badge-info');
    expect(screen.getByText('collecting tests...')).toBeInTheDocument();

    const pairedResult: Item = {
      id: 'item_res_1',
      sessionId: 'sess_1',
      seq: 2,
      kind: 'tool_result',
      createdAt: '2026-12-24T00:00:01Z',
      callId: 'call_1',
      data: {
        status: 'SUCCESS',
        exitCode: 0,
        stdout: 'passed 10/10',
        mode: 'docker',
        durationMs: 320,
      },
    };
    rerender(<RichToolResultView call={runningCall} result={pairedResult} />);
    expect(screen.getByText('exit 0')).toHaveClass('tv-badge-success');
    expect(screen.getByText('passed 10/10')).toBeInTheDocument();
  });
});

describe('RichToolResultView entry component', () => {
  it('routes web_search, web_fetch, and run_command and returns null for others or pure rejections', () => {
    const { container, rerender } = render(
      <RichToolResultView
        call={makeToolCall({
          tool: 'web_search',
          data: { query: 'test', engine: 'duckduckgo', results: [], resultCount: 0 },
        })}
      />,
    );
    expect(screen.getByTestId('web-search-result')).toBeInTheDocument();

    rerender(
      <RichToolResultView
        call={makeToolCall({
          tool: 'web_fetch',
          data: { url: 'https://example.com', finalUrl: 'https://example.com', content: 'body' },
        })}
      />,
    );
    expect(screen.getByTestId('web-fetch-result')).toBeInTheDocument();

    rerender(
      <RichToolResultView
        call={makeToolCall({
          tool: 'run_command',
          data: { status: 'SUCCESS', exitCode: 0, stdout: 'ok', argv: ['true'], mode: 'docker' },
        })}
      />,
    );
    expect(screen.getByTestId('command-result')).toBeInTheDocument();

    rerender(
      <RichToolResultView
        call={makeToolCall({
          tool: 'run_command',
          status: 'rejected',
          error: 'EXECUTION_NOT_AUTHORIZED',
          data: {},
        })}
      />,
    );
    expect(container.firstChild).toBeNull();

    rerender(
      <RichToolResultView
        call={makeToolCall({
          tool: 'web_search',
          status: 'rejected',
          error: 'WEB_ACCESS_DENIED',
          data: {},
        })}
      />,
    );
    expect(container.firstChild).toBeNull();

    rerender(
      <RichToolResultView
        call={makeToolCall({
          tool: 'read_file',
          data: { content: 'abc' },
        })}
      />,
    );
    expect(container.firstChild).toBeNull();
  });
});
