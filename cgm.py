#!/usr/bin/env python3
"""
PHP Code-Graph Memory (cgm)
A standalone local code intelligence index for PHP and JS/TS/Vue codebases.
"""

__version__ = "0.1.0"

import argparse
import bisect
import contextlib
import fnmatch
import glob
import hashlib
import itertools
import json
import os
import posixpath
import re
import sqlite3
import sys
import time
import urllib.parse
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from types import MappingProxyType
from typing import (Any, Callable, Dict, FrozenSet, Iterable, Iterator, List, Mapping, Optional,
                    Sequence, Set, Tuple)

try:
    import fcntl  # POSIX only; used for the advisory index lock.
except ImportError:
    fcntl = None

# Start-up cost is most of the CLI's wall time per query, so everything only
# `index`, `ui`, `serve` or the self-test needs is imported where it is used:
# tree_sitter* (parsing), multiprocessing (the pool), http.server and webbrowser
# (dashboard), urllib.request, mcp. A query imports only the stdlib basics.


def _load_fastmcp():
    """
    Imports the MCP SDK on demand. It costs ~0.4 s at start-up -- most of the
    CLI's wall time per query -- and only `serve` needs it.
    """
    try:
        from mcp.server.fastmcp import FastMCP
        return FastMCP
    except ImportError:
        try:
            from mcp.server import MCPServer as FastMCP
            return FastMCP
        except ImportError:
            return None

# Local directory and registry paths
CGM_DIR = os.path.expanduser("~/.cgm")
CGM_DBS_DIR = os.path.join(CGM_DIR, "dbs")
REGISTRY_PATH = os.path.join(CGM_DIR, "registry.json")


class CgmError(Exception):
    """
    A user-facing failure raised by library code. `main` prints it as
    `Error: <message>` and exits 1; the dashboard turns it into a JSON error.
    (A bare sys.exit here was a BaseException the dashboard's `except
    Exception` missed, so the request thread died with no response.)
    """


class CgmLockedError(CgmError):
    """The project is being indexed by another process."""


# Common PHP standard built-in functions to avoid cluttering call graph with stdlib
PHP_BUILTIN_FUNCTIONS = {
    'abs', 'array_change_key_case', 'array_chunk', 'array_column', 'array_combine',
    'array_count_values', 'array_diff', 'array_diff_assoc', 'array_diff_key',
    'array_fill', 'array_filter', 'array_flip', 'array_intersect', 'array_intersect_assoc',
    'array_intersect_key', 'array_key_exists', 'array_key_first', 'array_key_last',
    'array_keys', 'array_map', 'array_merge', 'array_merge_recursive', 'array_pad',
    'array_pop', 'array_product', 'array_push', 'array_rand', 'array_reduce',
    'array_replace', 'array_replace_recursive', 'array_reverse', 'array_search',
    'array_shift', 'array_slice', 'array_splice', 'array_sum', 'array_unique',
    'array_unshift', 'array_values', 'array_walk', 'array_walk_recursive', 'arsort',
    'asort', 'assert', 'base64_decode', 'base64_encode', 'basename', 'bin2hex',
    'boolval', 'call_user_func', 'call_user_func_array', 'ceil', 'chdir', 'chmod',
    'chown', 'chr', 'chunk_split', 'class_alias', 'class_exists', 'class_implements',
    'class_parents', 'class_uses', 'clearstatcache', 'closedir', 'closelog', 'compact',
    'constant', 'copy', 'cos', 'count', 'crypt', 'ctype_alnum', 'ctype_alpha',
    'ctype_cntrl', 'ctype_digit', 'ctype_graph', 'ctype_lower', 'ctype_print',
    'ctype_punct', 'ctype_space', 'ctype_upper', 'ctype_xdigit', 'curl_close',
    'curl_copy_handle', 'curl_errno', 'curl_error', 'curl_escape', 'curl_exec',
    'curl_file_create', 'curl_getinfo', 'curl_init', 'curl_multi_add_handle',
    'curl_multi_close', 'curl_multi_errno', 'curl_multi_exec', 'curl_multi_getcontent',
    'curl_multi_info_read', 'curl_multi_init', 'curl_multi_remove_handle',
    'curl_multi_select', 'curl_multi_setopt', 'curl_multi_strerror', 'curl_pause',
    'curl_reset', 'curl_setopt', 'curl_setopt_array', 'curl_share_close',
    'curl_share_errno', 'curl_share_init', 'curl_share_setopt', 'curl_share_strerror',
    'curl_strerror', 'curl_unescape', 'curl_upkeep', 'curl_version', 'current',
    'date', 'date_add', 'date_create', 'date_create_from_format',
    'date_create_immutable', 'date_create_immutable_from_format', 'date_date_set',
    'date_default_timezone_get', 'date_default_timezone_set', 'date_diff',
    'date_format', 'date_get_last_errors', 'date_interval_create_from_date_string',
    'date_interval_format', 'date_isodate_set', 'date_modify', 'date_offset_get',
    'date_parse', 'date_parse_from_format', 'date_sub', 'date_sun_info',
    'date_sunrise', 'date_sunset', 'date_time_set', 'date_timestamp_get',
    'date_timestamp_set', 'date_timezone_get', 'date_timezone_set', 'debug_backtrace',
    'debug_print_backtrace', 'decbin', 'dechex', 'decoct', 'define', 'defined',
    'deg2rad', 'die', 'dirname', 'disk_free_space', 'disk_total_space', 'dl', 'each',
    'easter_date', 'easter_days', 'echo', 'empty', 'end', 'error_clear_last',
    'error_get_last', 'error_log', 'error_reporting', 'escapeshellarg', 'escapeshellcmd',
    'eval', 'exec', 'exit', 'exp', 'explode', 'extension_loaded', 'extract',
    'fclose', 'feof', 'fflush', 'fgetc', 'fgetcsv', 'fgets', 'file', 'file_exists',
    'file_get_contents', 'file_put_contents', 'fileatime', 'filectime', 'filegroup',
    'fileinode', 'filemtime', 'fileowner', 'fileperms', 'filesize', 'filetype',
    'filter_has_var', 'filter_id', 'filter_input', 'filter_input_array',
    'filter_list', 'filter_var', 'filter_var_array', 'floatval', 'flock', 'floor',
    'flush', 'fmod', 'fnmatch', 'fopen', 'forward_static_call',
    'forward_static_call_array', 'fpassthru', 'fprintf', 'fputcsv', 'fputs', 'fread',
    'fscanf', 'fseek', 'fstat', 'ftell', 'ftruncate', 'func_get_arg',
    'func_get_args', 'func_num_args', 'function_exists', 'fwrite',
    'gc_collect_cycles', 'gc_disable', 'gc_enable', 'gc_enabled', 'gc_mem_caches',
    'gc_status', 'get_called_class', 'get_cfg_var', 'get_class', 'get_class_methods',
    'get_class_vars', 'get_current_user', 'get_debug_type', 'get_declared_classes',
    'get_declared_interfaces', 'get_declared_traits', 'get_defined_constants',
    'get_defined_functions', 'get_defined_vars', 'get_extension_funcs',
    'get_headers', 'get_html_translation_table', 'get_include_path',
    'get_included_files', 'get_loaded_extensions', 'get_magic_quotes_gpc',
    'get_magic_quotes_runtime', 'get_mangled_object_vars', 'get_meta_tags',
    'get_object_vars', 'get_parent_class', 'get_resource_id', 'get_resource_type',
    'get_resources', 'getenv', 'getimagesize', 'getimagesizefromstring',
    'getlastmod', 'getmygid', 'getmyinode', 'getmypid', 'getmyuid', 'getopt',
    'getprotobyname', 'getprotobynumber', 'getrandmax', 'getrusage', 'getservbyname',
    'getservbyport', 'gettimeofday', 'gettype', 'glob', 'gmdate', 'gmmktime',
    'gmstrftime', 'gzcompress', 'gzdecode', 'gzdeflate', 'gzencode', 'gzinflate',
    'gzuncompress', 'hash', 'hash_algos', 'hash_copy', 'hash_equals', 'hash_file',
    'hash_final', 'hash_hkdf', 'hash_hmac', 'hash_hmac_algos', 'hash_hmac_file',
    'hash_init', 'hash_pbkdf2', 'hash_update', 'hash_update_file',
    'hash_update_stream', 'header', 'header_register_callback', 'header_remove',
    'headers_list', 'headers_sent', 'hebrev', 'hex2bin', 'hexdec', 'highlight_file',
    'highlight_string', 'hrtime', 'html_entity_decode', 'htmlentities',
    'htmlspecialchars', 'htmlspecialchars_decode', 'http_build_query', 'http_response_code',
    'hypot', 'iconv', 'iconv_get_encoding', 'iconv_mime_decode',
    'iconv_mime_decode_headers', 'iconv_mime_encode', 'iconv_set_encoding',
    'iconv_strlen', 'iconv_strpos', 'iconv_strrpos', 'iconv_substr', 'idate',
    'ignore_user_abort', 'implode', 'in_array', 'ini_alter', 'ini_get', 'ini_get_all',
    'ini_restore', 'ini_set', 'intdiv', 'interface_exists', 'intval', 'ip2long',
    'is_a', 'is_array', 'is_bool', 'is_callable', 'is_countable', 'is_dir',
    'is_executable', 'is_file', 'is_finite', 'is_float', 'is_infinite', 'is_int',
    'is_integer', 'is_iterable', 'is_link', 'is_long', 'is_nan', 'is_null',
    'is_numeric', 'is_object', 'is_readable', 'is_real', 'is_resource',
    'is_scalar', 'is_soap_fault', 'is_string', 'is_subclass_of', 'is_uploaded_file',
    'is_writable', 'is_writeable', 'isset', 'iterator_apply', 'iterator_count',
    'iterator_to_array', 'json_decode', 'json_encode', 'json_last_error',
    'json_last_error_msg', 'key', 'key_exists', 'krsort', 'ksort', 'lcfirst',
    'levenshtein', 'libxml_clear_errors', 'libxml_disable_entity_loader',
    'libxml_get_errors', 'libxml_get_last_error', 'libxml_set_external_entity_loader',
    'libxml_set_streams_context', 'libxml_use_internal_errors', 'link', 'linkinfo',
    'log', 'log10', 'log1p', 'long2ip', 'lstat', 'ltrim', 'mail', 'max',
    'mb_check_encoding', 'mb_chr', 'mb_convert_case', 'mb_convert_encoding',
    'mb_convert_kana', 'mb_convert_variables', 'mb_decode_mimeheader',
    'mb_decode_numericentity', 'mb_detect_encoding', 'mb_detect_order',
    'mb_encode_mimeheader', 'mb_encode_numericentity', 'mb_encoding_aliases',
    'mb_ereg', 'mb_ereg_match', 'mb_ereg_replace', 'mb_ereg_replace_callback',
    'mb_ereg_search', 'mb_ereg_search_getpos', 'mb_ereg_search_getregs',
    'mb_ereg_search_init', 'mb_ereg_search_pos', 'mb_ereg_search_regs',
    'mb_ereg_search_setpos', 'mb_eregi', 'mb_eregi_replace', 'mb_get_info',
    'mb_http_input', 'mb_http_output', 'mb_internal_encoding', 'mb_language',
    'mb_list_encodings', 'mb_ord', 'mb_output_handler', 'mb_parse_str',
    'mb_preferred_mime_name', 'mb_regex_encoding', 'mb_regex_set_options',
    'mb_scrub', 'mb_send_mail', 'mb_split', 'mb_str_split', 'mb_strcut',
    'mb_strimwidth', 'mb_stripos', 'mb_stristr', 'mb_strlen', 'mb_strpos',
    'mb_strrchr', 'mb_strrichr', 'mb_strripos', 'mb_strrpos', 'mb_strstr',
    'mb_strtolower', 'mb_strtoupper', 'mb_strwidth', 'mb_substitute_character',
    'mb_substr', 'mb_substr_count', 'md5', 'md5_file', 'memory_get_peak_usage',
    'memory_get_usage', 'metaphone', 'method_exists', 'microtime', 'min',
    'mkdir', 'mktime', 'move_uploaded_file', 'mt_getrandmax', 'mt_rand',
    'mt_srand', 'natcasesort', 'natsort', 'net_get_interfaces', 'next',
    'nl2br', 'nl_langinfo', 'number_format', 'ob_clean', 'ob_end_clean',
    'ob_end_flush', 'ob_flush', 'ob_get_clean', 'ob_get_contents', 'ob_get_flush',
    'ob_get_length', 'ob_get_level', 'ob_get_status', 'ob_gzhandler',
    'ob_implicit_flush', 'ob_list_handlers', 'ob_start', 'octdec', 'opendir',
    'openlog', 'ord', 'output_add_rewrite_var', 'output_reset_rewrite_vars',
    'pack', 'parse_ini_file', 'parse_ini_string', 'parse_str', 'parse_url',
    'passthru', 'pathinfo', 'pclose', 'pdo_drivers', 'pfsockopen', 'php_ini_loaded_file',
    'php_ini_scanned_files', 'php_sapi_name', 'php_strip_whitespace', 'php_uname',
    'phpinfo', 'phpversion', 'pi', 'popen', 'pos', 'pow', 'preg_filter',
    'preg_grep', 'preg_last_error', 'preg_last_error_msg', 'preg_match',
    'preg_match_all', 'preg_quote', 'preg_replace', 'preg_replace_callback',
    'preg_replace_callback_array', 'preg_split', 'prev', 'print', 'print_r',
    'printf', 'proc_close', 'proc_get_status', 'proc_nice', 'proc_open',
    'proc_terminate', 'property_exists', 'putenv', 'quoted_printable_decode',
    'quoted_printable_encode', 'quotemeta', 'rad2deg', 'rand', 'random_bytes',
    'random_int', 'range', 'rawurldecode', 'rawurlencode', 'readdir', 'readfile',
    'readlink', 'realpath', 'realpath_cache_get', 'realpath_cache_size',
    'register_shutdown_function', 'register_tick_function', 'rename', 'reset',
    'restore_error_handler', 'restore_exception_handler', 'restore_include_path',
    'rewind', 'rewinddir', 'rmdir', 'round', 'rsort', 'rtrim', 'scandir',
    'serialize', 'session_abort', 'session_cache_expire', 'session_cache_limiter',
    'session_commit', 'session_create_id', 'session_decode', 'session_destroy',
    'session_encode', 'session_gc', 'session_get_cookie_params', 'session_id',
    'session_module_name', 'session_name', 'session_regenerate_id',
    'session_register_shutdown', 'session_reset', 'session_save_path',
    'session_set_cookie_params', 'session_set_save_handler', 'session_start',
    'session_status', 'session_unset', 'session_write_close', 'set_error_handler',
    'set_exception_handler', 'set_file_buffer', 'set_include_path',
    'set_time_limit', 'setcookie', 'setrawcookie', 'settype', 'sha1', 'sha1_file',
    'shell_exec', 'shuffle', 'similar_text', 'simplexml_import_dom',
    'simplexml_load_file', 'simplexml_load_string', 'sin', 'sinh', 'sizeof',
    'sleep', 'socket_get_status', 'socket_set_blocking', 'socket_set_timeout',
    'sort', 'soundex', 'spl_autoload', 'spl_autoload_call', 'spl_autoload_extensions',
    'spl_autoload_functions', 'spl_autoload_register', 'spl_autoload_unregister',
    'spl_classes', 'spl_object_hash', 'spl_object_id', 'sprintf', 'sqrt', 'srand',
    'sscanf', 'stat', 'str_contains', 'str_ends_with', 'str_getcsv', 'str_increment',
    'str_ireplace', 'str_pad', 'str_repeat', 'str_replace', 'str_rot13',
    'str_shuffle', 'str_split', 'str_starts_with', 'str_word_count', 'strcasecmp',
    'strchr', 'strcmp', 'strcoll', 'strcspn', 'stream_bucket_append',
    'stream_bucket_make_writeable', 'stream_bucket_new', 'stream_bucket_prepend',
    'stream_context_create', 'stream_context_get_default', 'stream_context_get_options',
    'stream_context_get_params', 'stream_context_set_default', 'stream_context_set_option',
    'stream_context_set_params', 'stream_copy_to_stream', 'stream_filter_append',
    'stream_filter_prepend', 'stream_filter_register', 'stream_filter_remove',
    'stream_get_contents', 'stream_get_filters', 'stream_get_line',
    'stream_get_meta_data', 'stream_get_transports', 'stream_get_wrappers',
    'stream_is_local', 'stream_isatty', 'stream_notification_callback',
    'stream_register_wrapper', 'stream_resolve_include_path',
    'stream_select', 'stream_set_blocking', 'stream_set_chunk_size',
    'stream_set_read_buffer', 'stream_set_timeout', 'stream_set_write_buffer',
    'stream_socket_accept', 'stream_socket_client', 'stream_socket_enable_crypto',
    'stream_socket_get_name', 'stream_socket_pair', 'stream_socket_recvfrom',
    'stream_socket_sendto', 'stream_socket_server', 'stream_socket_shutdown',
    'stream_supports_lock', 'stream_wrapper_register', 'stream_wrapper_restore',
    'stream_wrapper_unregister', 'strftime', 'strip_tags', 'stripcslashes',
    'stripos', 'stripslashes', 'stristr', 'strlen', 'strnatcasecmp', 'strnatcmp',
    'strncasecmp', 'strncmp', 'strpbrk', 'strpos', 'strptime', 'strrchr',
    'strrev', 'strripos', 'strrpos', 'strspn', 'strstr', 'strtok', 'strtolower',
    'strtotime', 'strtoupper', 'strtr', 'strval', 'substr', 'substr_compare',
    'substr_count', 'substr_replace', 'sys_get_temp_dir', 'syslog', 'system',
    'tan', 'tanh', 'tempnam', 'time', 'time_nanosleep', 'time_sleep_until',
    'timezone_abbreviations_list', 'timezone_identifiers_list', 'timezone_location_get',
    'timezone_name_from_abbr', 'timezone_name_get', 'timezone_offset_get',
    'timezone_open', 'timezone_transitions_get', 'timezone_version_get', 'tmpfile',
    'token_get_all', 'token_name', 'touch', 'trait_exists', 'trigger_error',
    'trim', 'uasort', 'ucfirst', 'ucwords', 'uksort', 'umask', 'uniqid',
    'unlink', 'unpack', 'unregister_tick_function', 'unserialize', 'unset',
    'urldecode', 'urlencode', 'user_error', 'usleep', 'usort', 'utf8_decode',
    'utf8_encode', 'var_dump', 'var_export', 'version_compare', 'vfprintf',
    'vprintf', 'vsprintf', 'wordwrap'
}


# slots=True on the three hot dataclasses: an index of a 20k-file codebase holds ~150k Symbols and
# ~515k RawEdges in memory at once, and dropping the per-instance __dict__ is the
# cheapest available reduction in peak RSS.
@dataclass(slots=True)
class Symbol:
    id: Optional[int]
    fqn: str
    type: str  # class | interface | trait | enum | method | function | property | constant | enum_case | file | route
    file: str
    line_start: int
    line_end: int
    signature: Optional[str]
    docblock: Optional[str]
    visibility: Optional[str]  # public | protected | private | None
    is_static: int
    is_abstract: int
    parent_class: Optional[str]
    file_hash: str
    indexed_at: str
    return_type: Optional[str] = None


@dataclass(slots=True)
class RawEdge:
    from_fqn: str
    to_fqn: Optional[str]
    edge_type: str  # CALLS | EXTENDS | IMPLEMENTS | USES_TRAIT | INCLUDES | ROUTE | DYNAMIC_UNRESOLVED
    raw_expression: Optional[str]
    file: str
    line: int
    kind: str  # 'this_method' | 'self_static' | 'parent' | 'scoped_class' | 'new' | 'function'
               # | 'param_var' | 'local_var' | 'chain' | 'this_prop' | 'include' | 'dynamic'
               # | 'extends' | 'implements' | 'uses_trait' | 'container' | 'route'
               # | 'view' | 'route_name' | 'relation_prop' | 'relation_name'
               # | 'dispatch' | 'ability' | 'http' (scope_class URL path, method_name verb)
               # | 'form_event' (scope_class template name, method_name event or None)
               # | 'binding' (not an edge: a container binding, see _binding_edge)
    scope_class: Optional[str] = None
    method_name: Optional[str] = None
    current_class: Optional[str] = None
    current_ns: Optional[str] = None
    file_aliases: Optional[Dict[str, str]] = None
    # kind 'container' keeps container_lookup()'s `via` here.
    via_method: Optional[str] = None
    # `$this->prop->m()`: the property name (`$prop`); its type is scope_class when
    # the class itself declares it, otherwise pass 2 looks it up in the ancestors.
    prop_name: Optional[str] = None
    # kind 'chain': receiver_desc() of the receiver expression.
    receiver: Optional[Tuple] = None


@dataclass(slots=True)
class Edge:
    id: Optional[int]
    from_fqn: str
    to_fqn: Optional[str]
    edge_type: str
    raw_expression: Optional[str]
    file: str
    line: int
    # Lower-cased method name of an unresolved `$x->name()` / `$x::name()`. Lets
    # `callers` list call sites that may reach a method whose name is unique,
    # without scanning raw_expression. NULL for every resolved edge.
    callee_name: Optional[str] = None


# AST Node structure: (type: str, start_byte: int, end_byte: int, children: List[ASTNode])
ASTNode = Tuple[str, int, int, List['ASTNode']]


class PHPParserEngine:
    def __init__(self):
        import tree_sitter
        import tree_sitter_php
        self.language = tree_sitter.Language(tree_sitter_php.language_php())
        self.parser = tree_sitter.Parser(self.language)

    def parse_to_py_tree(self, code_bytes: bytes) -> Tuple[ASTNode, bool]:
        tree = self.parser.parse(code_bytes)
        has_error = tree.root_node.has_error
        cursor = tree.walk()
        return self._cursor_to_tree(cursor), has_error

    def _cursor_to_tree(self, cursor: 'tree_sitter.TreeCursor') -> ASTNode:
        node = cursor.node
        node_type = node.type
        start_byte = node.start_byte
        end_byte = node.end_byte

        children = []
        if cursor.goto_first_child():
            while True:
                children.append(self._cursor_to_tree(cursor))
                if not cursor.goto_next_sibling():
                    break
            cursor.goto_parent()

        return (node_type, start_byte, end_byte, children)


def get_text(node: ASTNode, code_bytes: bytes) -> str:
    """Safely extracts UTF-8 string slice from source buffer."""
    return code_bytes[node[1]:node[2]].decode('utf-8', errors='replace')


def get_child_by_type(node: ASTNode, type_name: str) -> Optional[ASTNode]:
    for c in node[3]:
        if c[0] == type_name:
            return c
    return None


def get_children_by_type(node: ASTNode, type_name: str) -> List[ASTNode]:
    return [c for c in node[3] if c[0] == type_name]


def build_line_offsets(code_bytes: bytes) -> List[int]:
    """Builds offset table for O(log N) line number lookup."""
    return [0] + [i + 1 for i, b in enumerate(code_bytes) if b == 10]


def get_line(byte_offset: int, line_offsets: List[int]) -> int:
    """Returns 1-indexed line number for a byte offset."""
    return bisect.bisect_right(line_offsets, byte_offset)


def extract_docblock(parent: ASTNode, child_idx: int, code_bytes: bytes, line_offsets: List[int]) -> Optional[str]:
    """Finds an immediate preceding comment (docblock) for a declaration node."""
    idx = child_idx - 1
    while idx >= 0:
        prev = parent[3][idx]
        if prev[0] in ('attribute_list', 'attribute_group'):
            idx -= 1
            continue
        if prev[0] == 'comment':
            curr_line = get_line(parent[3][child_idx][1], line_offsets)
            prev_line = get_line(prev[2], line_offsets)
            if curr_line - prev_line <= 3:
                return get_text(prev, code_bytes)
        break
    return None


def extract_signature(node: ASTNode, code_bytes: bytes) -> str:
    """Extracts a clean, normalized declaration signature."""
    body = get_child_by_type(node, 'declaration_list') or get_child_by_type(node, 'compound_statement')
    if body:
        sig_bytes = code_bytes[node[1]:body[1]].strip()
    else:
        sig_bytes = code_bytes[node[1]:node[2]].rstrip(b';').strip()
    return ' '.join(sig_bytes.decode('utf-8', errors='replace').split())


def extract_modifiers(node: ASTNode, code_bytes: bytes) -> Tuple[Optional[str], int, int]:
    """Extracts visibility, is_static, is_abstract flags."""
    visibility = None
    is_static = 0
    is_abstract = 0

    for c in node[3]:
        if c[0] == 'visibility_modifier' or c[0] in ('public', 'protected', 'private'):
            visibility = get_text(c, code_bytes).strip()
        elif c[0] == 'static_modifier' or (c[0] == 'name' and get_text(c, code_bytes) == 'static'):
            is_static = 1
        elif c[0] == 'abstract_modifier' or (c[0] == 'name' and get_text(c, code_bytes) == 'abstract'):
            is_abstract = 1

    return visibility, is_static, is_abstract


def _use_clause(clause: ASTNode, code_bytes: bytes) -> Tuple[Optional[str], Optional[str], bool, bool]:
    """
    (target, alias, is_function, is_const) for one namespace_use_clause.

    Read from the AST, not the text. Splitting on ' as ' missed every
    `use Foo AS Bar` -- PHP keywords are case-insensitive and legacy code
    does write the upper-case form -- so the alias silently resolved into the current
    namespace instead.
    """
    target = alias = None
    is_func = is_const = False
    saw_as = False
    for c in clause[3]:
        ctype = c[0]
        if ctype == 'function':
            is_func = True
        elif ctype == 'const':
            is_const = True
        elif ctype == 'as':
            saw_as = True
        elif ctype in ('name', 'qualified_name', 'namespace_name', 'fully_qualified_name'):
            text = get_text(c, code_bytes).strip()
            if saw_as:
                alias = text
            elif target is None:
                target = text.lstrip('\\')
    if target and not alias:
        alias = target.split('\\')[-1]
    return target, alias, is_func, is_const


def extract_uses_from_block(nodes: List[ASTNode], code_bytes: bytes) -> Dict[str, str]:
    """Builds alias map from namespace_use_declaration nodes in a scope."""
    aliases: Dict[str, str] = {}
    for node in nodes:
        if node[0] != 'namespace_use_declaration':
            continue

        decl_func = False
        decl_const = False
        group_prefix = None

        for child in node[3]:
            if child[0] == 'function':
                decl_func = True
            elif child[0] == 'const':
                decl_const = True
            elif child[0] == 'namespace_name':
                group_prefix = get_text(child, code_bytes).lstrip('\\')
            elif child[0] == 'namespace_use_clause':
                target, alias, is_func, is_const = _use_clause(child, code_bytes)
                if target:
                    prefix = 'func:' if (decl_func or is_func) else (
                        'const:' if (decl_const or is_const) else '')
                    aliases[prefix + alias] = target
            elif child[0] == 'namespace_use_group':
                for gchild in child[3]:
                    if gchild[0] != 'namespace_use_clause':
                        continue
                    target, alias, is_func, is_const = _use_clause(gchild, code_bytes)
                    if not target:
                        continue
                    full_target = f"{group_prefix}\\{target}" if group_prefix else target
                    prefix = 'func:' if (decl_func or is_func) else (
                        'const:' if (decl_const or is_const) else '')
                    aliases[prefix + alias] = full_target

    return aliases


def extract_type_from_node(type_node: ASTNode, code_bytes: bytes) -> Optional[str]:
    """Extracts class/interface/trait type name from a parameter type node."""
    ttype = type_node[0]
    if ttype == 'named_type':
        return get_text(type_node, code_bytes)
    elif ttype == 'optional_type':
        for c in type_node[3]:
            if c[0] == 'named_type':
                return get_text(c, code_bytes)
    elif ttype in ('union_type', 'intersection_type'):
        for c in type_node[3]:
            if c[0] == 'named_type':
                return get_text(c, code_bytes)
    return None


def extract_param_types(func_or_method_node: ASTNode, code_bytes: bytes) -> Dict[str, str]:
    """Extracts declared class type hints for parameters in a function/method."""
    params_node = get_child_by_type(func_or_method_node, 'formal_parameters')
    if not params_node:
        return {}
    param_map: Dict[str, str] = {}
    for p in params_node[3]:
        if p[0] in ('simple_parameter', 'property_promotion_parameter', 'variadic_parameter'):
            var_name = None
            type_name = None
            for c in p[3]:
                if c[0] == 'variable_name':
                    var_name = get_text(c, code_bytes)
                elif c[0] in ('named_type', 'optional_type', 'union_type', 'intersection_type'):
                    type_name = extract_type_from_node(c, code_bytes)
            if var_name and type_name:
                param_map[var_name] = type_name
    return param_map


TYPE_NODE_TYPES = ('named_type', 'optional_type', 'union_type', 'intersection_type')

INCLUDE_NODE_TYPES = (
    'include_expression', 'include_once_expression',
    'require_expression', 'require_once_expression',
)

# `/** @var Foo $x */` and the legacy `/* @var $x Foo */` argument order.
VAR_DOC_A = re.compile(r'@var\s+([\\A-Za-z_][\\A-Za-z0-9_]*)\s+(\$[A-Za-z_][A-Za-z0-9_]*)')
VAR_DOC_B = re.compile(r'@var\s+(\$[A-Za-z_][A-Za-z0-9_]*)\s+([\\A-Za-z_][\\A-Za-z0-9_]*)')

# Scalar/pseudo types that must never be treated as a class receiver.
NON_CLASS_TYPES = {
    'int', 'integer', 'float', 'double', 'string', 'bool', 'boolean', 'array',
    'object', 'mixed', 'void', 'null', 'callable', 'iterable', 'never',
    'false', 'true', 'self', 'static', 'parent', 'this',
}


RETURN_DOC_TAG = re.compile(r'@return\s+(\S+)')
TEMPLATE_DOC_TAG = re.compile(
    r'@(?:phpstan-|psalm-)?template(?:-covariant|-contravariant)?\s+(\w+)'
    r'(?:[ \t]+(?:of|as)[ \t]+([^\s*]+))?')
# `= \\Laravel\\Sanctum\\PersonalAccessToken` after a bound: the template's default.
TEMPLATE_DEFAULT = re.compile(r'[ \t]*=[ \t]*(?=\S)')
# {template name: the class its default or `of` bound names, or None}: see doc_templates().
TemplateBounds = Mapping[str, Optional[str]]
NO_TEMPLATES: TemplateBounds = MappingProxyType({})
_GENERIC_ARGS = re.compile(r'<[^<>]*>')
# PHPStan's conditional return on a parameter being null, as Laravel 10+ helpers
# write it: `@return ($to is null ? \Illuminate\Routing\Redirector : \...\RedirectResponse)`.
# The other branch may itself be a condition (`($key is string ? mixed : null)`).
COND_RETURN_DOC_TAG = re.compile(
    r'@return\s+\(\s*(\$[A-Za-z_]\w*)\s+is\s+null\s*\?\s*([^:()]+?)\s*:\s*'
    r'(\([^()]*\)|[^\s()]+)\s*\)')
# A return decided by a boolean template with a declared default:
# `@template TAsync of bool = false` on Laravel's PendingRequest, and
# `@phpstan-return (TAsync is false ? Response : PromiseInterface)` on its
# `get()`/`post()`/`send()`, whose `@return` is the bare union.
TEMPLATE_BOOL_DEFAULT_TAG = re.compile(
    r'@(?:phpstan-|psalm-)?template\s+(\w+)\s+of\s+bool\s*=\s*(true|false)\b')
COND_TEMPLATE_RETURN_TAG = re.compile(
    r'@(?:phpstan-|psalm-)return\s+\(\s*(\w+)\s+is\s+(true|false)\s*\?\s*([^:()]+?)\s*:\s*'
    r'([^\s()]+)\s*\)')
# Laravel 9's helpers.php documents a plain union (`Redirector|RedirectResponse`)
# where 10+ write the condition above: what a call without the first argument
# (or with null) returns, and what one with it returns.
LARAVEL_HELPER_RETURNS = {
    'auth': ('\\Illuminate\\Contracts\\Auth\\Factory', '\\Illuminate\\Contracts\\Auth\\Guard'),
    'cache': ('\\Illuminate\\Cache\\CacheManager', None),
    'config': ('\\Illuminate\\Config\\Repository', None),
    'cookie': ('\\Illuminate\\Cookie\\CookieJar', '\\Symfony\\Component\\HttpFoundation\\Cookie'),
    'logs': ('\\Illuminate\\Log\\LogManager', '\\Psr\\Log\\LoggerInterface'),
    'redirect': ('\\Illuminate\\Routing\\Redirector', '\\Illuminate\\Http\\RedirectResponse'),
    'request': ('\\Illuminate\\Http\\Request', None),
    'response': ('\\Illuminate\\Contracts\\Routing\\ResponseFactory', '\\Illuminate\\Http\\Response'),
    'session': ('\\Illuminate\\Session\\SessionManager', None),
    'trans': ('\\Illuminate\\Contracts\\Translation\\Translator', None),
    'url': ('\\Illuminate\\Contracts\\Routing\\UrlGenerator', None),
    'validator': ('\\Illuminate\\Contracts\\Validation\\Factory',
                  '\\Illuminate\\Contracts\\Validation\\Validator'),
    'view': ('\\Illuminate\\Contracts\\View\\Factory', '\\Illuminate\\Contracts\\View\\View'),
}
SELF_RETURN_TYPES = ('static', 'self', '$this')

# Laravel auth: which model `user()` returns, read from config/auth.php.
AUTH_GUARD_METHODS = frozenset(('user', 'guard'))
AUTH_FACTORIES = ('Illuminate\\Contracts\\Auth\\Factory', 'Illuminate\\Auth\\AuthManager',
                  'Illuminate\\Support\\Facades\\Auth')
AUTH_GUARDS = ('Illuminate\\Contracts\\Auth\\Guard', 'Illuminate\\Contracts\\Auth\\StatefulGuard')
AUTH_STATEFUL_GUARD = 'Illuminate\\Contracts\\Auth\\StatefulGuard'
HTTP_REQUEST_USER = 'Illuminate\\Http\\Request::user'
GUARD_TAG = 'guard:'

# Eloquent. Recognised by ancestry, so they need not be indexed.
ELOQUENT_MODEL = 'Illuminate\\Database\\Eloquent\\Model'
ELOQUENT_BUILDER = 'Illuminate\\Database\\Eloquent\\Builder'
ELOQUENT_RELATION = 'Illuminate\\Database\\Eloquent\\Relations\\Relation'
ELOQUENT_COLLECTION = 'Illuminate\\Database\\Eloquent\\Collection'
# `fullName(): Attribute` makes `$model->full_name` an accessor.
ELOQUENT_ATTRIBUTE = 'Illuminate\\Database\\Eloquent\\Casts\\Attribute'
ELOQUENT_RELATIONS_NS = '\\Illuminate\\Database\\Eloquent\\Relations\\'
# `$this->hasMany(Post::class)` -> the relation class it returns.
RELATION_FACTORIES = {
    'hasone': 'HasOne', 'hasmany': 'HasMany', 'belongsto': 'BelongsTo',
    'belongstomany': 'BelongsToMany', 'morphone': 'MorphOne', 'morphmany': 'MorphMany',
    'morphtomany': 'MorphToMany', 'morphedbymany': 'MorphToMany',
    'hasonethrough': 'HasOneThrough', 'hasmanythrough': 'HasManyThrough',
}
# Relations whose property (`$post->author`) is one model, not a collection.
SINGULAR_RELATIONS = frozenset(('HasOne', 'BelongsTo', 'MorphOne', 'HasOneThrough', 'MorphTo'))
# Builder/relation methods that return one model of the builder's type. Their
# docblocks say `Model|static|null` (≤9) or `TModel` (10+); neither is readable.
BUILDER_MODEL_METHODS = frozenset((
    'first', 'firstorfail', 'firstornew', 'firstorcreate', 'firstwhere', 'find',
    'findorfail', 'findornew', 'sole', 'create', 'forcecreate', 'make',
    'updateorcreate', 'newmodelinstance',
))

# Collections of models: the second slot of a pass-2 type (`(cls, model)`)
# carries the element model through these. Builder/relation methods returning
# models of the builder's type (`Collection<int, TModel>`, unreadable as written);
# `Model::all()` too.
BUILDER_COLLECTION_METHODS = frozenset((
    'get', 'findmany', 'cursor', 'lazy', 'lazybyid', 'lazybyiddesc', 'paginate',
    'simplepaginate', 'cursorpaginate',
))
SUPPORT_COLLECTION = 'Illuminate\\Support\\Collection'
# Classes iterating over elements of one model (by ancestry, or the name itself
# when it is not indexed).
ELEMENT_CONTAINERS = (
    ELOQUENT_COLLECTION, SUPPORT_COLLECTION, 'Illuminate\\Support\\LazyCollection',
    'Illuminate\\Contracts\\Pagination\\Paginator',
    'Illuminate\\Contracts\\Pagination\\LengthAwarePaginator',
    'Illuminate\\Contracts\\Pagination\\CursorPaginator',
    'Illuminate\\Pagination\\AbstractPaginator', 'Illuminate\\Pagination\\AbstractCursorPaginator',
)
# Collection methods returning one element (`TValue`, unreadable as written) ...
COLLECTION_ELEMENT_METHODS = frozenset((
    'first', 'last', 'firstwhere', 'firstorfail', 'sole', 'find', 'pop', 'shift', 'pull',
))
# ... and those returning a collection of the same elements. Any other method keeps
# its declared class and drops the element: `map()` returns `static` with new ones.
COLLECTION_SAME_METHODS = frozenset((
    'filter', 'reject', 'where', 'wherestrict', 'wherein', 'whereinstrict', 'wherenotin',
    'wherenotinstrict', 'wherenull', 'wherenotnull', 'wherebetween', 'wherenotbetween',
    'whereinstanceof', 'sortby', 'sortbydesc', 'sort', 'sortdesc', 'sortkeys',
    'sortkeysdesc', 'values', 'unique', 'uniquestrict', 'take', 'takeuntil', 'takewhile',
    'skip', 'skipuntil', 'skipwhile', 'slice', 'reverse', 'each', 'keyby', 'except',
    'only', 'forpage', 'diff', 'intersect', 'shuffle', 'tap', 'when', 'unless',
    'whenempty', 'whennotempty', 'push', 'prepend', 'put', 'forget', 'fresh', 'load',
    'loadmissing', 'loadcount', 'loadmorph', 'append', 'makehidden', 'makevisible',
    'tobase', 'collect', 'getcollection',
))
# Methods whose closure argument's first parameter is one element: collections
# (`->map(fn ($post) ...)`) and Eloquent builders (`->each(...)`) ...
ELEMENT_CLOSURE_METHODS = frozenset((
    'each', 'map', 'filter', 'reject', 'first', 'last', 'contains', 'doesntcontain',
    'every', 'some', 'sum', 'avg', 'average', 'max', 'min', 'sortby', 'sortbydesc',
    'groupby', 'keyby', 'mapwithkeys', 'flatmap', 'partition', 'search', 'unique',
    'transform', 'sole', 'takeuntil', 'takewhile', 'skipuntil', 'skipwhile',
    'maptogroups', 'countby', 'eachbyid', 'chunkmap', 'through',
))
# ... and builder methods passing a collection of elements (`->chunk(100, fn ($rows) ...)`).
CHUNK_CLOSURE_METHODS = frozenset(('chunk', 'chunkbyid', 'chunkbyiddesc'))


# What the first parameter of a closure passed to these methods is, when the
# closure does not declare it: the receiver itself (`when`, `tap` pass `$this`); a
# nested query on the receiver's model (`where(function ($q) ...)`); a query on the
# model a relation argument names (`whereHas('posts', fn ($q) => ...)`); a join
# clause; a fresh query builder (sub-queries).
CLOSURE_SELF_METHODS = frozenset(('when', 'unless', 'tap'))
CLOSURE_NESTED_METHODS = frozenset(('where', 'orwhere', 'wherenot', 'orwherenot',
                                    'wherenested'))
CLOSURE_RELATION_METHODS = frozenset((
    'has', 'orhas', 'doesnthave', 'ordoesnthave', 'wherehas', 'orwherehas',
    'wheredoesnthave', 'orwheredoesnthave', 'withwherehas', 'with', 'withcount',
    'load', 'loadmissing', 'loadcount',
))
# Relation methods that exist only on Eloquent: typed even when the receiver is not.
CLOSURE_RELATION_ONLY = frozenset((
    'wherehas', 'orwherehas', 'wheredoesnthave', 'orwheredoesnthave', 'withwherehas',
))
# Eloquent methods naming relations in strings: `with('posts.author')` is a
# CALLS edge to `posts()` on the receiver's model and `author()` on its related one.
# Every string (and array element or key) counts for the variadic ones, the first
# argument for the rest; only the load* ones work on an Eloquent collection.
RELATION_NAME_VARIADIC = frozenset((
    'with', 'without', 'withonly', 'withcount', 'withexists', 'load', 'loadmissing',
    'loadcount', 'loadexists',
))
RELATION_NAME_FIRST = frozenset((
    'has', 'orhas', 'doesnthave', 'ordoesnthave', 'wherehas', 'orwherehas',
    'wheredoesnthave', 'orwheredoesnthave', 'withwherehas', 'whererelation',
    'orwhererelation', 'wheredoesnthaverelation', 'orwheredoesnthaverelation',
    'withsum', 'withavg', 'withmin', 'withmax', 'withaggregate', 'loadsum', 'loadavg',
    'loadmin', 'loadmax', 'loadaggregate',
))
CLOSURE_JOIN_METHODS = frozenset(('join', 'leftjoin', 'rightjoin', 'crossjoin',
                                  'joinsub', 'leftjoinsub', 'rightjoinsub'))
CLOSURE_SUBQUERY_METHODS = frozenset((
    'whereexists', 'orwhereexists', 'wherenotexists', 'orwherenotexists', 'wherein',
    'orwherein', 'wherenotin', 'orwherenotin', 'selectsub', 'fromsub', 'union',
    'unionall',
))
QUERY_BUILDER = 'Illuminate\\Database\\Query\\Builder'
JOIN_CLAUSE = 'Illuminate\\Database\\Query\\JoinClause'
# `Post::withTrashed()`: macros SoftDeletingScope registers on the builder of a model
# that uses SoftDeletes. Edges point at the method registering each macro.
SOFT_DELETES_TRAIT = 'Illuminate\\Database\\Eloquent\\SoftDeletes'
SOFT_DELETING_SCOPE = 'Illuminate\\Database\\Eloquent\\SoftDeletingScope'
SOFT_DELETE_MACROS = {
    'withtrashed': 'WithTrashed', 'withouttrashed': 'WithoutTrashed',
    'onlytrashed': 'OnlyTrashed', 'restore': 'Restore', 'restoreorcreate': 'RestoreOrCreate',
}
# Eloquent attribute casts: what `$post->published_at` reads as. Built-in
# cast names (lower-cased, without a `:format` suffix) -> class; a cast missing
# here (`array`, `timestamp`, `decimal:2`) is a known attribute of no class type.
CARBON = 'Illuminate\\Support\\Carbon'
CAST_KEYWORD_TYPES = {
    'date': CARBON, 'datetime': CARBON, 'custom_datetime': CARBON,
    'immutable_date': 'Carbon\\CarbonImmutable', 'immutable_datetime': 'Carbon\\CarbonImmutable',
    'immutable_custom_datetime': 'Carbon\\CarbonImmutable',
    'collection': 'Illuminate\\Support\\Collection',
}
# Framework cast classes (`AsCollection::class`) -> what the attribute reads as.
CAST_CLASS_TYPES = {
    'illuminate\\database\\eloquent\\casts\\ascollection': 'Illuminate\\Support\\Collection',
    'illuminate\\database\\eloquent\\casts\\asenumcollection': 'Illuminate\\Support\\Collection',
    'illuminate\\database\\eloquent\\casts\\asarrayobject':
        'Illuminate\\Database\\Eloquent\\Casts\\ArrayObject',
    'illuminate\\database\\eloquent\\casts\\asstringable': 'Illuminate\\Support\\Stringable',
}
# Columns every model casts to a date unless it turns timestamps off.
TIMESTAMP_ATTRIBUTES = ('created_at', 'updated_at')
CAST_CLASS_PREFIX = 'class:'
# trait_prop_call resolves a trait's `$this->prop->m()` once per class using the
# trait; past this many users it gives up rather than slow pass 2 down.
TRAIT_USERS_LIMIT = 200
# ... and those returning the builder they are called on.
SOFT_DELETE_BUILDER_MACROS = frozenset(('withtrashed', 'withouttrashed', 'onlytrashed'))
# `whereEmail($x)`: the query builder's __call turns any undeclared `where...` into this.
QUERY_DYNAMIC_WHERE = QUERY_BUILDER + '::dynamicWhere'

# Methods of PHP built-in classes and interfaces (lower-cased), for a call an indexed
# class inherits from one of them (`now()->format()` -> `DateTime::format`).
# An external ancestor missing from this table is trusted only when it is the only one.
_DATE_METHODS = frozenset((
    'format', 'gettimezone', 'getoffset', 'gettimestamp', 'getmicrosecond', 'diff',
    '__wakeup', '__serialize', '__unserialize',
))
# DateTime/DateTimeImmutable methods returning the (modified) object itself.
BUILTIN_STATIC_METHODS = frozenset((
    'modify', 'add', 'sub', 'settimezone', 'settimestamp', 'setdate', 'setisodate',
    'settime', 'setmicrosecond',
))
_THROWABLE_METHODS = frozenset((
    'getmessage', 'getcode', 'getfile', 'getline', 'gettrace', 'getprevious',
    'gettraceasstring', '__tostring',
))
BUILTIN_CLASS_METHODS: Dict[str, FrozenSet[str]] = {
    'datetimeinterface': _DATE_METHODS,
    'datetime': _DATE_METHODS | BUILTIN_STATIC_METHODS | {'createfromformat', 'getlasterrors'},
    'datetimeimmutable': _DATE_METHODS | BUILTIN_STATIC_METHODS | {'createfromformat',
                                                                    'getlasterrors'},
    'throwable': _THROWABLE_METHODS,
    'jsonserializable': frozenset(('jsonserialize',)),
    'serializable': frozenset(('serialize', 'unserialize')),
    'countable': frozenset(('count',)),
    'arrayaccess': frozenset(('offsetexists', 'offsetget', 'offsetset', 'offsetunset')),
    'iteratoraggregate': frozenset(('getiterator',)),
    'iterator': frozenset(('current', 'key', 'next', 'rewind', 'valid')),
    'traversable': frozenset(),
    'stringable': frozenset(('__tostring',)),
    'unitenum': frozenset(('cases',)),
    'backedenum': frozenset(('cases', 'from', 'tryfrom')),
    # Symfony's File / UploadedFile extend it: `$request->file('x')->getSize()`.
    'splfileinfo': frozenset((
        'getatime', 'getbasename', 'getctime', 'getextension', 'getfileinfo', 'getfilename',
        'getgroup', 'getinode', 'getlinktarget', 'getmtime', 'getowner', 'getpath',
        'getpathinfo', 'getpathname', 'getperms', 'getrealpath', 'getsize', 'gettype', 'isdir',
        'isexecutable', 'isfile', 'islink', 'isreadable', 'iswritable', 'openfile',
        'setfileclass', 'setinfoclass', '__tostring')),
}
for _exc in ('exception', 'error', 'errorexception', 'runtimeexception', 'logicexception',
             'invalidargumentexception', 'domainexception', 'lengthexception',
             'outofrangeexception', 'outofboundsexception', 'overflowexception',
             'rangeexception', 'underflowexception', 'unexpectedvalueexception',
             'badfunctioncallexception', 'badmethodcallexception', 'typeerror',
             'valueerror', 'argumentcounterror', 'arithmeticerror', 'divisionbyzeroerror',
             'jsonexception', 'pdoexception'):
    BUILTIN_CLASS_METHODS[_exc] = _THROWABLE_METHODS


def doc_templates(*docblocks: Optional[str]) -> TemplateBounds:
    """
    The names `@template` tags declare -- type variables, not classes -- each
    with the one class its bound names, as written (`@template TModel of
    \\Illuminate\\Database\\Eloquent\\Model`), else None (no bound, a scalar, a
    union). A declared default (`of HasAbilities = PersonalAccessToken`) is what
    an unspecified template is, so it wins over the bound. A type naming the
    template stands for that class. A later docblock (the method's, after its
    class's) redeclares a name.
    """
    out: Dict[str, Optional[str]] = {}
    for doc in docblocks:
        if doc and '@template' in doc:
            for m in TEMPLATE_DOC_TAG.finditer(doc):
                if not m.group(2):
                    out[m.group(1)] = None
                    continue
                # `of HasOneOrMany<TIntermediate, TDeclaring>`: spaces inside `<>`.
                bound = read_doc_type(doc, m.start(2))
                default = TEMPLATE_DEFAULT.match(doc, m.start(2) + len(bound))
                if default:
                    bound = read_doc_type(doc, default.end())
                t = normalize_return_type(bound)
                out[m.group(1)] = t if t != 'static' else None
    return out


def normalize_return_type(text: Optional[str],
                          templates: TemplateBounds = NO_TEMPLATES) -> Optional[str]:
    """
    The one class a return type names, as written, 'static' for
    `static`/`self`/`$this`, or None. Generic arguments are dropped; so are
    `null`, scalars and `Foo[]` (arrays): `Collection|static[]|null` ->
    `Collection`. Two classes left (`Builder|static`) is ambiguous -> None, and
    so is a `mixed`/`object` member. A template variable stands for the class
    its bound names (`TModel|null` -> `Model`); one without such a bound gives None.
    """
    if not text:
        return None
    text = text.strip()
    while '<' in text:
        stripped = _GENERIC_ARGS.sub('', text)
        if stripped == text:
            return None
        text = stripped
    found: Set[str] = set()
    for part in text.replace('(', '').replace(')', '').split('|'):
        part = part.strip().lstrip('?')
        if not part or part.endswith('[]'):
            continue
        if part.lower() in SELF_RETURN_TYPES:
            found.add('static')
            continue
        if part.lstrip('\\').lower() in ('mixed', 'object'):
            # `mixed|stdClass` says "anything"; the class is one example of it.
            return None
        if part in templates:
            part = templates[part]
            if part is None:
                return None
        elif part.lstrip('\\').lower() in NON_CLASS_TYPES or not _CLASS_NAME_RE.fullmatch(part):
            continue
        found.add(part)
    return found.pop() if len(found) == 1 else None


# Element types. A stored type `#array<\App\Post>` is an array of Posts:
# the element is known, the container is no class. `Collection<\App\Post>` is a
# class holding them (the second slot of a pass-2 type).
ARRAY_OF = '#array'
ARRAY_TYPES = frozenset(('array', 'list', 'iterable', 'non-empty-array', 'non-empty-list'))
# `@param`/`@var` tags (names after the type: `&$x`, legacy `$x Foo`).
PARAM_DOC_TAG = re.compile(r'@param\s+')
VAR_DOC_TAG = re.compile(r'@var\s+')
_DOC_VAR_AFTER = re.compile(r'\s+&?\s*(\.\.\.)?\s*(\$[A-Za-z_]\w*)')


def read_doc_type(text: str, start: int) -> str:
    """The type written at `text[start:]`, up to whitespace outside `<>`, `()`, `{}`."""
    depth = 0
    i = start
    while i < len(text):
        ch = text[i]
        if ch in '<({':
            depth += 1
        elif ch in '>)}' and depth > 0:
            depth -= 1
        elif ch.isspace() and depth == 0:
            break
        i += 1
    return text[start:i]


def _split_top(text: str, sep: str) -> List[str]:
    """`text` split at `sep` outside `<>`, `()`, `{}`."""
    out, depth, cur = [], 0, []
    for ch in text:
        if ch in '<({':
            depth += 1
        elif ch in '>)}':
            depth -= 1
        if ch == sep and depth == 0:
            out.append(''.join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append(''.join(cur))
    return out


def _element_class(text: str, templates: TemplateBounds) -> Optional[str]:
    """`text` when it names one class an element can be (not a scalar, template, `static`)."""
    text = text.strip().lstrip('?')
    low = text.lstrip('\\').lower()
    if not _CLASS_NAME_RE.fullmatch(text) or low in NON_CLASS_TYPES or low == 'stdclass' \
            or text in templates:
        return None
    return text


def doc_element_type(text: Optional[str], templates: TemplateBounds = NO_TEMPLATES
                     ) -> Tuple[bool, Optional[str]]:
    """
    (is_array, Element) for a type as written. Element is the one class its
    arrays and collections hold -- `Foo[]`, `array<int, Foo>`, `Collection<Foo>`,
    `Collection|Foo[]`, `HasMany<Foo, $this>` -- else None. is_array is True
    when no member names a class (`Foo[]|null`, `array`): the value is an array.
    """
    if not text:
        return False, None
    text = text.strip()
    if text.startswith('(') and text.endswith(')'):
        text = text[1:-1]
    is_array = True
    elems: Set[str] = set()
    for part in _split_top(text, '|'):
        part = part.strip().lstrip('?')
        low = part.lstrip('\\').lower()
        if not part:
            continue
        if part.endswith('[]'):
            elem = _element_class(part[:-2], templates)
            if elem:
                elems.add(elem)
        elif '<' in part and part.endswith('>'):
            base, _, args = part[:-1].partition('<')
            cands = [c for c in (_element_class(a, templates) for a in _split_top(args, ','))
                     if c]
            if base.lstrip('\\').lower() not in ARRAY_TYPES:
                is_array = False
            if cands:
                # `BelongsTo<TRelated, TDeclaring>`; `Collection<TKey, TValue>`.
                relation = base.rsplit('\\', 1)[-1] in RELATION_FACTORIES.values() \
                    or base.rsplit('\\', 1)[-1] in SINGULAR_RELATIONS
                elems.add(cands[0] if relation else cands[-1])
        elif low in ('mixed', 'object') or low not in NON_CLASS_TYPES:
            is_array = False
    return is_array, (elems.pop() if len(elems) == 1 else None)


def _short_name(name: str) -> str:
    return name.rsplit('\\', 1)[-1].lower()


def typed_with_element(native: Optional[str], doc: Optional[str],
                       templates: TemplateBounds = NO_TEMPLATES) -> Optional[str]:
    """
    The type stored for a return or a parameter, as written: the class the
    native type (else the docblock) names -- normalize_return_type() -- with
    the element its arrays/collections hold (`Collection<Foo>`, `#array<Foo>`).
    A docblock gives a native type its element only when it agrees with it: an
    array of something (`array` + `Foo[]`, `Collection` + `Foo[]`), or the same
    class (`Collection` + `Collection<int, Foo>`).
    """
    written = native if native is not None else doc
    t = normalize_return_type(written, templates)
    if t == 'static' or not written:
        return t
    is_array, elem = doc_element_type(written, templates)
    if elem is None and native is not None and doc:
        d_array, d_elem = doc_element_type(doc, templates)
        d_t = normalize_return_type(doc, templates)
        if d_elem is not None and (d_array or t is None
                                   or (d_t and d_t != 'static'
                                       and _short_name(d_t) == _short_name(t))):
            elem = d_elem
    if elem is None:
        return t
    if t is not None:
        return f"{t}<{elem}>"
    return f"{ARRAY_OF}<{elem}>" if is_array else None


def split_element(t: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """(base, element) of a typed_with_element() type; base None for an array of."""
    if not t or '<' not in t:
        return t, None
    base, _, elem = t.partition('<')
    return (None if base == ARRAY_OF else base), elem[:-1]


def _param_class(param_types: Dict[str, str], var: str) -> Optional[str]:
    """The class a parameter is (none for an array of elements)."""
    return split_element(param_types.get(var))[0]


def doc_param_types(node: ASTNode, docblock: Optional[str], code_bytes: bytes,
                    line: int, param_types: Dict[str, str],
                    templates: TemplateBounds = NO_TEMPLATES
                    ) -> Tuple[Dict[str, str], Dict[str, List[Tuple[int, Tuple]]]]:
    """
    What the function's `@param` tags add to extract_param_types():
    (param_types, var_types seed). A declared class gains the element of a tag
    that agrees with it (`Collection $xs` + `@param Collection<int, Foo> $xs`:
    `Collection<Foo>` in param_types). A parameter declaring no class takes the
    tag's class and element (`@param Foo $x`, `@param Foo[] $xs`) as a var_types
    entry at `line`, the function's first: a later assignment to it still wins.
    Union tags naming two classes give nothing (see typed_with_element).
    """
    out = dict(param_types)
    seed: Dict[str, List[Tuple[int, Tuple]]] = {}
    if not docblock or '@param' not in docblock:
        return out, seed
    docs: Dict[str, str] = {}
    for m in PARAM_DOC_TAG.finditer(docblock):
        written = read_doc_type(docblock, m.end())
        if written.startswith('$'):
            continue    # `@param $x Foo` (legacy order) is rare: skip it
        after = _DOC_VAR_AFTER.match(docblock, m.end() + len(written))
        if after and not after.group(1):
            docs.setdefault(after.group(2), written)
    if not docs:
        return out, seed
    params = get_child_by_type(node, 'formal_parameters')
    for p in (params[3] if params else ()):
        if p[0] not in ('simple_parameter', 'property_promotion_parameter'):
            continue
        var = get_child_by_type(p, 'variable_name')
        name = get_text(var, code_bytes) if var else None
        doc = docs.get(name) if name else None
        if doc is None:
            continue
        native = next((get_text(c, code_bytes) for c in p[3]
                       if c[0] in TYPE_NODE_TYPES + ('primitive_type',)), None)
        t = typed_with_element(native, doc, templates)
        if not t or t == 'static':
            continue
        base, elem = split_element(t)
        if name in out:
            if elem and base is not None and base == normalize_return_type(native):
                out[name] = f"{out[name]}<{elem}>"
        elif native is None or base is None:
            desc = ('of', base, elem) if elem else ('class', base)
            seed[name] = [(line, desc if desc[0] == 'class' else ('chain', desc))]
    return out, seed


def _relation_return(body: Optional[ASTNode], code_bytes: bytes,
                     ns: str, aliases: Dict[str, str]) -> Optional[str]:
    """
    `\\...\\Relations\\HasMany<\\App\\Post>` for a method returning
    `$this->hasMany(Post::class)` (constraints chained after it allowed), else None.
    """
    if body is None:
        return None
    for stmt in body[3]:
        if stmt[0] != 'return_statement':
            continue
        expr = next((c for c in stmt[3] if c[0] == 'member_call_expression'), None)
        while expr is not None and expr[0] == 'member_call_expression':
            obj = expr[3][0] if expr[3] else None
            if obj is not None and obj[0] == 'variable_name' \
                    and get_text(obj, code_bytes) == '$this':
                rel = RELATION_FACTORIES.get((_call_name_after(expr, '->', code_bytes) or '').lower())
                args = _call_arguments(expr)
                related = _class_const_name(args[0], code_bytes) if args else None
                if rel is None or related is None:
                    return None
                return f"{ELOQUENT_RELATIONS_NS}{rel}<{qualify_type_name(related, ns, aliases)}>"
            expr = obj
        return None
    return None


def template_default_return(docblock: Optional[str], class_doc: Optional[str]) -> Optional[str]:
    """
    The branch of a `@phpstan-return (T is false ? A : B)` that T's declared
    default (`@template T of bool = false`, on the class or the method) takes,
    as written; None without such a tag or default.
    """
    m = COND_TEMPLATE_RETURN_TAG.search(docblock) if docblock and 'return' in docblock else None
    if m is None:
        return None
    defaults = dict(TEMPLATE_BOOL_DEFAULT_TAG.findall(class_doc or ''))
    defaults.update(TEMPLATE_BOOL_DEFAULT_TAG.findall(docblock))
    default = defaults.get(m.group(1))
    if default is None:
        return None
    return m.group(3) if default == m.group(2) else m.group(4)


def method_return_type(node: ASTNode, docblock: Optional[str], code_bytes: bytes,
                       ns: str, aliases: Dict[str, str],
                       class_doc: Optional[str] = None) -> Optional[str]:
    """
    Return type stored on a method/function symbol for typing call receivers in
    pass 2: a relation with its related model (`_relation_return`), else the
    declared type, else the docblock's `@return` -- fully qualified (`\\Ns\\T`;
    a caller in another file has other imports) or 'static'.
    """
    rel = _relation_return(get_child_by_type(node, 'compound_statement'), code_bytes, ns, aliases)
    if rel is not None:
        return rel
    declared = None
    seen_params = False
    for c in node[3]:
        if c[0] == 'formal_parameters':
            seen_params = True
        elif seen_params and c[0] in TYPE_NODE_TYPES:
            declared = get_text(c, code_bytes)
            break
        elif seen_params and c[0] in ('compound_statement', ';'):
            break
    doc = None
    if docblock and '@return' in docblock:
        m = RETURN_DOC_TAG.search(docblock)
        doc = read_doc_type(docblock, m.start(1)) if m else None
    templates = doc_templates(class_doc, docblock)
    t = typed_with_element(declared, doc, templates)
    if t is None and declared is None:
        # `Response|PromiseInterface`, decided by `TAsync`'s default.
        t = typed_with_element(None, template_default_return(docblock, class_doc), templates)
    if t is None or t == 'static':
        return t
    return qualify_typed(t, ns, aliases)


def conditional_return(node: ASTNode, docblock: Optional[str], code_bytes: bytes,
                       ns: str, aliases: Dict[str, str],
                       laravel_helper: Optional[str] = None) -> Optional[str]:
    """
    `?N:Null:Other` for a function whose return type depends on whether its
    parameter N is null -- PHPStan's `@return ($to is null ? A : B)`, or the
    LARAVEL_HELPER_RETURNS answer for Laravel's own helpers.php (`laravel_helper`
    is the function's lower-cased name there) -- else None. Null/Other are
    qualified classes, empty when that branch names none (`mixed`, a scalar,
    a nested condition). Pass 2 picks a branch by the call's arguments.
    """
    params = get_child_by_type(node, 'formal_parameters')
    names = [get_text(v, code_bytes) for p in (params[3] if params else [])
             if p[0] in ('simple_parameter', 'variadic_parameter')
             for v in p[3] if v[0] == 'variable_name']
    m = COND_RETURN_DOC_TAG.search(docblock) if docblock and '@return' in docblock else None
    if m is not None:
        param, null_t, other_t = m.groups()
    elif laravel_helper in LARAVEL_HELPER_RETURNS and names:
        param = names[0]
        null_t, other_t = LARAVEL_HELPER_RETURNS[laravel_helper]
    else:
        return None
    if param not in names:
        return None
    templates = doc_templates(docblock)

    def branch(text: Optional[str]) -> str:
        t = normalize_return_type(text, templates) if text and '?' not in text else None
        return qualify_type_name(t, ns, aliases) if t and t != 'static' else ''

    null_q, other_q = branch(null_t), branch(other_t)
    if not null_q and not other_q:
        return None
    return f"?{names.index(param)}:{null_q}:{other_q}"


def _clean_type_name(name: Optional[str]) -> Optional[str]:
    """Drops nullable markers and rejects scalar/pseudo types."""
    if not name:
        return None
    name = name.strip().lstrip('?')
    if not name or name.lstrip('\\').lower() in NON_CLASS_TYPES:
        return None
    return name


def _assigned_var_name(assign_node: ASTNode, code_bytes: bytes) -> Optional[str]:
    """Returns the plain `$var` target of an assignment, or None for anything else."""
    if not assign_node[3]:
        return None
    target = assign_node[3][0]
    if target[0] != 'variable_name':
        return None
    return get_text(target, code_bytes)


def _assignment_rhs(assign_node: ASTNode) -> Optional[ASTNode]:
    saw_eq = False
    for c in assign_node[3]:
        if c[0] == '=':
            saw_eq = True
        elif saw_eq:
            return c
    return None


# `@var Foo` / `@var ?Foo` / `@var Foo|null` / `@var Collection<Foo>` on a property.
PROP_DOC_VAR = re.compile(r'@var\s+([^\s*]+)')
_CLASS_NAME_RE = re.compile(r'\\?[A-Za-z_][\\A-Za-z0-9_]*')
# `@see \\Illuminate\\Log\\LogManager` on a facade, `@mixin \\Illuminate\\Database\\Connection`
# on a class whose __call passes calls on. `@see Foo::bar()` names a method, not a class.
DOC_SEE_CLASS = re.compile(r'@see\s+(\\?[A-Za-z_][\\A-Za-z0-9_]*)(?![\\A-Za-z0-9_:(])')
DOC_MIXIN_CLASS = re.compile(r'@mixin\s+(\\?[A-Za-z_][\\A-Za-z0-9_]*)(?![\\A-Za-z0-9_:(])')


def class_forward_targets(class_docblock: Optional[str], accessor: Optional[ASTNode],
                          code_bytes: bytes, ns: str, aliases: Dict[str, str]) -> Optional[str]:
    """
    Classes that calls this class does not declare are passed on to, qualified
    and `|`-separated, or None. Stored in a class symbol's return_type.

    A Laravel facade (`accessor` is its getFacadeAccessor() node) forwards to
    its `@see` classes first: the framework keeps them on every facade and they
    name the concrete class, while the accessor is often a contract
    (`GateContract::class`) or a container key (`'log'`). A key is stored as
    is, without the leading backslash every class target has; pass 2 looks it
    up in the container bindings. `@mixin` -- the PHPDoc tag for a class whose
    __call/__callStatic passes calls on -- applies to any class
    (`DatabaseManager` -> `Connection`).
    """
    doc = class_docblock or ''
    found: List[str] = []
    if accessor is not None:
        found.extend(qualify_type_name(m.group(1), ns, aliases)
                     for m in DOC_SEE_CLASS.finditer(doc))
        body = get_child_by_type(accessor, 'compound_statement')
        for stmt in (body[3] if body else []):
            if stmt[0] != 'return_statement' or len(stmt[3]) < 2:
                continue
            abstract = container_abstract(stmt[3][1], code_bytes, None)
            if abstract is None or '|' in abstract:
                continue
            if abstract.startswith("'"):
                found.append(abstract[1:-1])
            else:
                found.append(qualify_type_name(abstract, ns, aliases))
    if '@mixin' in doc:
        found.extend(qualify_type_name(m.group(1), ns, aliases)
                     for m in DOC_MIXIN_CLASS.finditer(doc))
    unique = list(dict.fromkeys(found))
    return '|'.join(unique) if unique else None


# `@method [static] [Type] name(...)`: a method a class answers through
# __call/__callStatic (Carbon's `addDays()`, a facade's proxied calls).
DOC_METHOD_TAG = re.compile(r'@method[ \t]+([^\n(]*?)\b([A-Za-z_]\w*)[ \t]*\(')


def doc_method_edges(class_fqn: str, docblock: Optional[str], doc_line: int,
                     ns: str, aliases: Dict[str, str], file_rel_path: str) -> List[RawEdge]:
    """
    Kind 'method' bindings for the class's `@method` tags: abstract =
    `Class::name`, concrete = the qualified class the method returns, 'static'
    (`$this`/`static`/`self`), or '' when it names no single class. `doc_line`
    is the docblock's first line. Like the other bindings they reach the
    `bindings` table, which an incremental run keeps for untouched files --
    the symbols it keeps carry no docblock.
    """
    if not docblock or '@method' not in docblock:
        return []
    templates = doc_templates(docblock)
    out: List[RawEdge] = []
    for m in DOC_METHOD_TAG.finditer(docblock):
        written = m.group(1).strip()
        # `@method static Foo bar()` is static; a lone `static` is the modifier too.
        if written == 'static' or written.startswith(('static ', 'static\t')):
            written = written[6:].strip()
        t = normalize_return_type(written, templates)
        concrete = (t if t is None or t == 'static'
                    else qualify_type_name(t, ns, aliases).lstrip('\\'))
        out.append(RawEdge(
            from_fqn=class_fqn,
            to_fqn=concrete or '',
            edge_type='BINDING',
            raw_expression=None,
            file=file_rel_path,
            line=doc_line + docblock.count('\n', 0, m.start()),
            kind='binding',
            scope_class=f"{class_fqn}::{m.group(2)}",
            method_name='method',
        ))
    return out


def model_cast_edges(class_fqn: str, body: ASTNode, code_bytes: bytes,
                     line_offsets: List[int], ns: str, aliases: Dict[str, str],
                     file_rel_path: str) -> List[RawEdge]:
    """
    Kind 'cast' bindings for a class's Eloquent attribute casts: abstract =
    `Class::attribute`, concrete = a class (CAST_KEYWORD_TYPES), `class:X` for
    a cast class (an enum, a caster -- pass 2 decides), or '' for an attribute
    of no class type. Read from `$timestamps = false`, `$dates`, `$casts` and
    the array literals a `casts()` method returns, later ones winning as in
    Laravel. Written for any class; pass 2 applies them to models only.
    """
    found: Dict[str, Tuple[str, int]] = {}

    def add_casts(array: ASTNode) -> None:
        for key, value in _array_pairs(array):
            attr = _string_literal(key, code_bytes)
            if not attr:
                continue
            line = get_line(key[1], line_offsets)
            text = _string_literal(value, code_bytes)
            cls = _class_const_name(value, code_bytes)
            if text is not None:
                found[attr] = (CAST_KEYWORD_TYPES.get(text.split(':', 1)[0].strip().lower(), ''),
                               line)
            elif cls is not None and cls.lower() not in ('self', 'static', 'parent'):
                found[attr] = (CAST_CLASS_PREFIX
                               + qualify_type_name(cls, ns, aliases).lstrip('\\'), line)
            else:
                found[attr] = ('', line)

    casts_prop: Optional[ASTNode] = None
    casts_method: Optional[ASTNode] = None
    for member in body[3]:
        if member[0] == 'property_declaration':
            for pel in get_children_by_type(member, 'property_element'):
                pvar = get_child_by_type(pel, 'variable_name')
                name = get_text(pvar, code_bytes) if pvar else ''
                value = pel[3][-1] if len(pel[3]) >= 3 else None
                if value is None:
                    continue
                if name == '$timestamps' and value[0] == 'boolean' \
                        and get_text(value, code_bytes).lower() == 'false':
                    for attr in TIMESTAMP_ATTRIBUTES:
                        found.setdefault(attr, ('', get_line(member[1], line_offsets)))
                elif name == '$dates' and value[0] == 'array_creation_expression':
                    for el in value[3]:
                        if el[0] == 'array_element_initializer' and len(el[3]) == 1:
                            attr = _string_literal(el[3][0], code_bytes)
                            if attr:
                                found[attr] = (CARBON, get_line(el[1], line_offsets))
                elif name == '$casts' and value[0] == 'array_creation_expression':
                    casts_prop = value
        elif member[0] == 'method_declaration':
            m_name = get_child_by_type(member, 'name')
            if m_name and get_text(m_name, code_bytes).lower() == 'casts':
                casts_method = member
    if casts_prop is not None:
        add_casts(casts_prop)
    m_body = get_child_by_type(casts_method, 'compound_statement') if casts_method else None
    for stmt in (m_body[3] if m_body else []):
        if stmt[0] != 'return_statement' or len(stmt[3]) < 2:
            continue
        ret = stmt[3][1]
        if ret[0] == 'array_creation_expression':
            add_casts(ret)
        elif ret[0] == 'function_call_expression':   # array_merge(parent::casts(), [...])
            for arg in _call_arguments(ret):
                if arg[0] == 'array_creation_expression':
                    add_casts(arg)
    return [RawEdge(
        from_fqn=class_fqn,
        to_fqn=concrete,
        edge_type='BINDING',
        raw_expression=None,
        file=file_rel_path,
        line=line,
        kind='binding',
        scope_class=f"{class_fqn}::{attr}",
        method_name='cast',
    ) for attr, (concrete, line) in found.items()]


# Laravel container registration (`$this->app->singleton(Abstract::class,
# Concrete::class)`, `$this->app->alias(Concrete::class, 'key')` -- the reverse
# order) and lookup (`app(X)`, `$this->app->make(X)`) method names.
CONTAINER_BIND_METHODS = frozenset((
    'bind', 'bindif', 'singleton', 'singletonif', 'scoped', 'scopedif', 'alias'))
CONTAINER_MAKE_METHODS = frozenset(('make', 'makewith'))
LARAVEL_CONTAINER_CLASS = 'Illuminate\\Container\\Container'
LARAVEL_APP_FACADE = 'Illuminate\\Support\\Facades\\App'
LARAVEL_HELPERS_FILE = 'Illuminate/Foundation/helpers.php'
CONTAINER_LOOKUP_NODES = ('function_call_expression', 'member_call_expression',
                          'scoped_call_expression', 'subscript_expression')


def _call_arguments(call: ASTNode) -> List[ASTNode]:
    """Argument expressions of a call node, in order (a named argument's value)."""
    args = get_child_by_type(call, 'arguments')
    return [a[3][-1] for a in (args[3] if args else []) if a[0] == 'argument' and a[3]]


def _string_literal(node: ASTNode, code_bytes: bytes) -> Optional[str]:
    """Value of a quoted string with no interpolation, or None."""
    if node[0] not in ('string', 'encapsed_string'):
        return None
    parts: List[str] = []
    for c in node[3]:
        if c[0] in ('string_content', 'string_value'):
            parts.append(get_text(c, code_bytes))
        elif c[0] == 'escape_sequence':
            parts.append(get_text(c, code_bytes))
        elif c[0] not in ("'", '"'):
            return None
    return ''.join(parts).replace('\\\\', '\\')


def _class_const_name(node: ASTNode, code_bytes: bytes) -> Optional[str]:
    """`Foo::class` -> `Foo` as written (`self`/`static` included), else None."""
    if node[0] != 'class_constant_access_expression' or len(node[3]) != 3:
        return None
    cls, _, const = node[3]
    if get_text(const, code_bytes).lower() != 'class':
        return None
    if cls[0] in ('name', 'qualified_name', 'fully_qualified_name', 'relative_scope'):
        return get_text(cls, code_bytes)
    return None


def container_abstract(node: ASTNode, code_bytes: bytes,
                       current_class: Optional[str]) -> Optional[str]:
    """
    What a container argument names, in the form pass 2 resolves: `'key'`
    (quoted) for a string key, `\\Fqn` for a class-name string, the class as
    written for `Foo::class` (`self::class` -> the current class), else None.
    """
    s = _string_literal(node, code_bytes)
    if s is not None:
        if not s or '$' in s:
            return None
        return '\\' + s.lstrip('\\') if '\\' in s else f"'{s}'"
    name = _class_const_name(node, code_bytes)
    if name is None:
        return None
    if name.lower() in ('self', 'static'):
        return '\\' + current_class if current_class else None
    return name


def _container_object(node: ASTNode, code_bytes: bytes) -> Optional[str]:
    """
    For a node that holds the container: 'app' for the `app()` helper, ''
    for `$this->app` / `$app`; None for anything else.
    """
    if node[0] == 'variable_name':
        return '' if get_text(node, code_bytes) == '$app' else None
    if _this_prop_name(node, code_bytes) == '$app':
        return ''
    if node[0] == 'function_call_expression' and node[3] \
            and get_text(node[3][0], code_bytes).lstrip('\\').lower() == 'app' \
            and not _call_arguments(node):
        return 'app'
    return None


def container_lookup(node: ASTNode, code_bytes: bytes,
                     current_class: Optional[str]) -> Optional[Tuple[str, str]]:
    """
    (abstract, via) when `node` takes an object out of the Laravel container:
    `app(X)`, `resolve(X)`, bare `app()` (the application itself),
    `app()->make(X)`, `$this->app->make(X)`, `$app->make(X)`, `App::make(X)`,
    `$this->app['key']`, `$app['key']`, `app()['key']`. `via` says what pass 2
    must check before trusting it: 'app'/'resolve' (the global helper, unless
    the project defines its own), 'App' or another scope name (must be the App
    facade), '' (a `$app` object -- only when Laravel itself is indexed).
    """
    ntype = node[0]
    if ntype == 'function_call_expression':
        fn = node[3][0] if node[3] else None
        if fn is None or fn[0] not in ('name', 'qualified_name', 'fully_qualified_name'):
            return None
        name = get_text(fn, code_bytes).lstrip('\\').lower()
        if name not in ('app', 'resolve'):
            return None
        args = _call_arguments(node)
        if not args:
            return ("'app'", 'app') if name == 'app' else None
        abstract = container_abstract(args[0], code_bytes, current_class)
        return (abstract, name) if abstract else None
    if ntype in ('member_call_expression', 'scoped_call_expression'):
        sep = '->' if ntype == 'member_call_expression' else '::'
        m_name = _call_name_after(node, sep, code_bytes)
        if not m_name or m_name.lower() not in CONTAINER_MAKE_METHODS or not node[3]:
            return None
        obj = node[3][0]
        if ntype == 'member_call_expression':
            via = _container_object(obj, code_bytes)
        elif obj[0] in ('name', 'qualified_name', 'fully_qualified_name'):
            via = get_text(obj, code_bytes)
        else:
            via = None
        args = _call_arguments(node)
        if via is None or not args:
            return None
        abstract = container_abstract(args[0], code_bytes, current_class)
        return (abstract, via) if abstract else None
    if ntype == 'subscript_expression' and len(node[3]) >= 3:
        via = _container_object(node[3][0], code_bytes)
        if via is None:
            return None
        abstract = container_abstract(node[3][2], code_bytes, current_class)
        return (abstract, via) if abstract else None
    return None


def _closure_new_class(node: ASTNode, code_bytes: bytes) -> Optional[str]:
    """`fn () => new Foo(...)` / `function () { return new Foo(...); }` -> `Foo`."""
    if node[0] == 'arrow_function':
        exprs = [node[3][-1]] if node[3] else []
    elif node[0] == 'anonymous_function':
        body = get_child_by_type(node, 'compound_statement')
        exprs = [s[3][1] for s in (body[3] if body else [])
                 if s[0] == 'return_statement' and len(s[3]) > 1]
    else:
        return None
    names = set()
    for expr in exprs:
        if expr[0] != 'object_creation_expression':
            return None
        cls = next((c for c in expr[3]
                    if c[0] in ('name', 'qualified_name', 'fully_qualified_name')), None)
        if cls is None:
            return None
        names.add(get_text(cls, code_bytes))
    return names.pop() if len(names) == 1 else None


def _concrete_class(node: ASTNode, code_bytes: bytes,
                    current_class: Optional[str]) -> Optional[str]:
    """The class a binding's concrete argument names, as written, or None."""
    abstract = container_abstract(node, code_bytes, current_class)
    if abstract is not None:
        return None if abstract.startswith("'") else abstract
    return _closure_new_class(node, code_bytes)


def _array_pairs(array_node: ASTNode) -> List[Tuple[ASTNode, ASTNode]]:
    """(key, value) nodes of each `key => value` element of an array literal."""
    return [(el[3][0], el[3][2]) for el in array_node[3]
            if el[0] == 'array_element_initializer' and len(el[3]) == 3 and el[3][1][0] == '=>']


def _binding_edge(from_fqn: str, kind: str, abstract: str, concrete: str,
                  current_ns: str, aliases: Dict[str, str],
                  file_rel_path: str, line: int) -> RawEdge:
    """
    A container binding or global class alias found in pass 1. It travels with
    the raw edges out of the worker, is split off by parse_files and ends up in
    the `bindings` table, never in `edges`. `abstract` is a key (kind 'key'),
    an alias name ('alias') or a class as written ('class'); class names are
    qualified here with this file's imports.
    """
    if kind == 'class':
        abstract = qualify_type_name(abstract, current_ns, aliases).lstrip('\\')
    return RawEdge(
        from_fqn=from_fqn,
        to_fqn=qualify_type_name(concrete, current_ns, aliases).lstrip('\\'),
        edge_type='BINDING',
        raw_expression=None,
        file=file_rel_path,
        line=line,
        kind='binding',
        scope_class=abstract,
        method_name=kind,
    )


def container_binding_from_call(call: ASTNode, method: str, from_fqn: str,
                                current_class: Optional[str], current_ns: str,
                                aliases: Dict[str, str], file_rel_path: str,
                                code_bytes: bytes, line: int) -> Optional[RawEdge]:
    """
    `->bind/singleton/scoped(Abstract, Concrete)` or `->alias(Concrete, Abstract)`
    -> a binding edge, or None. An alias of a key (`alias('image', Foo::class)`)
    would need a class -> key binding and is skipped.
    """
    args = _call_arguments(call)
    if len(args) < 2:
        return None
    abstract_node, concrete_node = (args[1], args[0]) if method == 'alias' else (args[0], args[1])
    abstract = container_abstract(abstract_node, code_bytes, current_class)
    concrete = _concrete_class(concrete_node, code_bytes, current_class)
    if abstract is None or concrete is None:
        return None
    if abstract.startswith("'"):
        return _binding_edge(from_fqn, 'key', abstract[1:-1], concrete, current_ns, aliases,
                             file_rel_path, line)
    return _binding_edge(from_fqn, 'class', abstract, concrete, current_ns, aliases,
                         file_rel_path, line)


def binding_table_edges(array_node: ASTNode, table: str, from_fqn: str,
                        current_class: Optional[str], current_ns: str,
                        aliases: Dict[str, str], file_rel_path: str, code_bytes: bytes,
                        line_offsets: List[int]) -> List[RawEdge]:
    """
    Bindings declared as array literals, read from the project's own framework
    code rather than a table per Laravel version:

    - 'core': `Application::registerCoreContainerAliases()`, `'log' =>
      [LogManager::class, LoggerInterface::class, ...]` -- the key and every
      later class resolve to the first class.
    - 'alias': `Facade::defaultAliases()`, `'DB' => DB::class`.
    - 'config': the `'aliases'` entry of `config/app.php` (all of it in
      Laravel <= 8, the additions merged into defaultAliases() since 9).
    - 'auth': `config/auth.php`, see auth_config_edges.
    """
    if table == 'auth':
        return auth_config_edges(array_node, from_fqn, current_ns, aliases, file_rel_path,
                                 code_bytes, line_offsets)
    out: List[RawEdge] = []
    for key_node, value in _array_pairs(array_node):
        key = _string_literal(key_node, code_bytes)
        if not key:
            continue
        line = get_line(key_node[1], line_offsets)
        if table == 'core':
            if value[0] != 'array_creation_expression':
                continue
            classes = [container_abstract(el[3][0], code_bytes, current_class)
                       for el in value[3] if el[0] == 'array_element_initializer' and el[3]]
            if not classes or not classes[0] or classes[0].startswith("'"):
                continue
            out.append(_binding_edge(from_fqn, 'key', key, classes[0], current_ns, aliases,
                                     file_rel_path, line))
            out.extend(_binding_edge(from_fqn, 'class', c, classes[0], current_ns, aliases,
                                     file_rel_path, line)
                       for c in classes[1:] if c and not c.startswith("'"))
        elif table == 'alias':
            concrete = _concrete_class(value, code_bytes, current_class)
            if concrete and '\\' not in key:
                out.append(_binding_edge(from_fqn, 'alias', key, concrete, current_ns, aliases,
                                         file_rel_path, line))
        elif table == 'config' and key == 'aliases':
            stack = [value]
            while stack:
                n = stack.pop()
                if n[0] == 'array_creation_expression':
                    out.extend(binding_table_edges(n, 'alias', from_fqn, current_class,
                                                   current_ns, aliases, file_rel_path,
                                                   code_bytes, line_offsets))
                else:
                    stack.extend(reversed(n[3]))
    return out


def _config_value(node: Optional[ASTNode], code_bytes: bytes) -> Optional[ASTNode]:
    """A config entry's value: the default of `env('KEY', default)`, else the node itself."""
    if node is not None and node[0] == 'function_call_expression' and node[3] \
            and get_text(node[3][0], code_bytes).lstrip('\\').lower() == 'env':
        args = _call_arguments(node)
        return args[1] if len(args) > 1 else None
    return node


def _literal_pairs(node: Optional[ASTNode], code_bytes: bytes) -> Dict[str, ASTNode]:
    """`'key' => value` entries of an array literal with a string key; {} for anything else."""
    if node is None or node[0] != 'array_creation_expression':
        return {}
    out: Dict[str, ASTNode] = {}
    for key_node, value in _array_pairs(node):
        key = _string_literal(key_node, code_bytes)
        if key is not None:
            out[key] = value
    return out


def auth_config_edges(array_node: ASTNode, from_fqn: str, current_ns: str,
                      aliases: Dict[str, str], file_rel_path: str, code_bytes: bytes,
                      line_offsets: List[int]) -> List[RawEdge]:
    """
    The user model of each guard in `config/auth.php` (the array holding
    'guards' and 'providers'): kind 'auth' bindings, abstract = guard name,
    and '' for the default guard (`defaults.guard`). A guard whose provider
    names no `model` (the 'database' driver) gets none. `env('KEY', default)`
    counts as its default.
    """
    top = _literal_pairs(array_node, code_bytes)
    guards = _literal_pairs(top.get('guards'), code_bytes)
    providers = _literal_pairs(top.get('providers'), code_bytes)
    if not guards or not providers:
        return []

    def literal(node: Optional[ASTNode]) -> Optional[str]:
        node = _config_value(node, code_bytes)
        return _string_literal(node, code_bytes) if node is not None else None

    models: Dict[str, Tuple[str, int]] = {}
    for name, cfg in providers.items():
        model = _config_value(_literal_pairs(cfg, code_bytes).get('model'), code_bytes)
        cls = _concrete_class(model, code_bytes, None) if model is not None else None
        if cls:
            models[name] = (cls, get_line(model[1], line_offsets))
    out: List[RawEdge] = []
    guard_models: Dict[str, Tuple[str, int]] = {}
    for name, cfg in guards.items():
        hit = models.get(literal(_literal_pairs(cfg, code_bytes).get('provider')) or '')
        if hit is not None:
            guard_models[name] = hit
            out.append(_binding_edge(from_fqn, 'auth', name, hit[0], current_ns, aliases,
                                     file_rel_path, hit[1]))
    default = guard_models.get(
        literal(_literal_pairs(top.get('defaults'), code_bytes).get('guard')) or '')
    if default is not None:
        out.append(_binding_edge(from_fqn, 'auth', '', default[0], current_ns, aliases,
                                 file_rel_path, default[1]))
    return out


def binding_table_kind(from_fqn: str) -> Optional[str]:
    """Which binding_table_edges() table a body declares, if any."""
    lowered = from_fqn.lower()
    if lowered.endswith('::registercorecontaineraliases'):
        return 'core'
    if lowered.endswith('::defaultaliases'):
        return 'alias'
    if lowered.startswith('file:') and lowered.replace('\\', '/').endswith('config/app.php'):
        return 'config'
    if lowered.startswith('file:') and ('/' + lowered[5:].replace('\\', '/')).endswith(
            '/config/auth.php'):
        return 'auth'
    return None


def _doc_class_type(docblock: Optional[str],
                    templates: TemplateBounds = NO_TEMPLATES) -> Optional[str]:
    """
    First class-like type named by a property's `@var` tag, or None. A class
    template (`@var TRelatedModel`) is its bound's class, or no class at all.
    """
    if not docblock or '@var' not in docblock:
        return None
    m = PROP_DOC_VAR.search(docblock)
    if not m:
        return None
    for part in m.group(1).split('|'):
        part = part.split('<', 1)[0].strip().lstrip('?')
        # `Foo[]` is an array, not a receiver; `$x` is the legacy argument order.
        if part.endswith('[]') or not _CLASS_NAME_RE.fullmatch(part):
            continue
        if part in templates:
            part = templates[part]
            if part is None:
                continue
        t = _clean_type_name(part)
        if t:
            return t
    return None


def _this_prop_name(node: Optional[ASTNode], code_bytes: bytes) -> Optional[str]:
    """`$name` for a `$this->name` access node, None for anything else."""
    if node is None or node[0] != 'member_access_expression' or len(node[3]) < 3:
        return None
    obj, arrow, name = node[3][0], node[3][1], node[3][2]
    if obj[0] != 'variable_name' or arrow[0] != '->' or name[0] != 'name':
        return None
    if get_text(obj, code_bytes) != '$this':
        return None
    return '$' + get_text(name, code_bytes)


def _prop_element(p_type: Optional[str], native: Optional[str], doc: Optional[str],
                  templates: TemplateBounds) -> Optional[str]:
    """
    `p_type` with the element a property's type holds: `Collection<Foo>`
    for `Collection $xs` + `@var Collection<int, Foo>`, `#array<Foo>` for
    `@var Foo[]` (no class: the property is an array). A docblock naming another
    class than `p_type` adds nothing (see typed_with_element).
    """
    if not doc and not native:
        return p_type
    base, elem = split_element(typed_with_element(native, doc, templates))
    if elem is None:
        return p_type
    if p_type is None:
        return f"{ARRAY_OF}<{elem}>" if base is None else None
    if base is not None and _short_name(base) == _short_name(p_type):
        return f"{p_type}<{elem}>"
    return p_type


def _var_doc_type(docblock: Optional[str]) -> Optional[str]:
    """The type a property's `@var` tag writes (balanced brackets), or None."""
    m = VAR_DOC_TAG.search(docblock) if docblock and '@var' in docblock else None
    written = read_doc_type(docblock, m.end()) if m else None
    return None if not written or written.startswith('$') else written


def collect_class_prop_types(class_body: ASTNode, code_bytes: bytes,
                             line_offsets: List[int],
                             templates: TemplateBounds = NO_TEMPLATES) -> Dict[str, str]:
    """
    {'$prop': type as written} for the properties of one class, so that
    `$this->prop->m()` can be typed. Sources, strongest first: the declared type,
    the property's `@var` docblock, constructor promotion, and -- for a property
    with neither -- what the constructor assigns to it (`$this->x = new Foo` or
    `$this->x = $typedParam`). Two different constructor assignments cancel out:
    no guess is better than a wrong confirmed edge. A type may carry the element
    its arrays or collections hold (`_prop_element`): `Collection<Foo>`, `#array<Foo>`.
    """
    types: Dict[str, str] = {}
    ctor = None
    ctor_idx = -1
    for j, member in enumerate(class_body[3]):
        if member[0] == 'property_declaration':
            p_type = None
            native = None
            for c in member[3]:
                if c[0] in TYPE_NODE_TYPES + ('primitive_type',):
                    native = get_text(c, code_bytes)
                    if c[0] != 'primitive_type':
                        p_type = _clean_type_name(extract_type_from_node(c, code_bytes))
                    break
            p_doc = extract_docblock(class_body, j, code_bytes, line_offsets)
            # Mockery declares `@template TExpected` on the property itself.
            p_templates = ({**templates, **doc_templates(p_doc)}
                           if p_doc and '@template' in p_doc else templates)
            if p_type is None:
                p_type = _doc_class_type(p_doc, p_templates)
            p_type = _prop_element(p_type, native, _var_doc_type(p_doc), p_templates)
            if p_type:
                for pel in get_children_by_type(member, 'property_element'):
                    pvar = get_child_by_type(pel, 'variable_name')
                    if pvar:
                        types[get_text(pvar, code_bytes)] = p_type
        elif member[0] == 'method_declaration':
            name = get_child_by_type(member, 'name')
            if name and get_text(name, code_bytes).lower() == '__construct':
                ctor = member
                ctor_idx = j
    if ctor is None:
        return types

    # `@param Collection<int, Foo> $xs` gives a promoted `Collection $xs` its element.
    ctor_doc = extract_docblock(class_body, ctor_idx, code_bytes, line_offsets)
    doc_params = doc_param_types(ctor, ctor_doc, code_bytes, 0,
                                 extract_param_types(ctor, code_bytes), templates)[0] \
        if ctor_doc and '@param' in ctor_doc else {}
    params = get_child_by_type(ctor, 'formal_parameters')
    for p in (params[3] if params else ()):
        if p[0] == 'property_promotion_parameter':
            var, p_type = None, None
            for c in p[3]:
                if c[0] == 'variable_name':
                    var = get_text(c, code_bytes)
                elif c[0] in TYPE_NODE_TYPES:
                    p_type = _clean_type_name(extract_type_from_node(c, code_bytes))
            if var and p_type:
                with_elem = doc_params.get(var)
                if with_elem and split_element(with_elem)[1] \
                        and _clean_type_name(split_element(with_elem)[0]) == p_type:
                    p_type = with_elem.lstrip('?')
                types.setdefault(var, p_type)

    body = get_child_by_type(ctor, 'compound_statement')
    if body is None:
        return types
    param_types = extract_param_types(ctor, code_bytes)
    assigned: Dict[str, Optional[str]] = {}
    stack = [body]
    while stack:
        n = stack.pop()
        if n[0] == 'assignment_expression' and n[3]:
            prop = _this_prop_name(n[3][0], code_bytes)
            rhs = _assignment_rhs(n)
            if prop and prop not in types and rhs is not None:
                t = None
                if rhs[0] == 'object_creation_expression':
                    for child in rhs[3]:
                        if child[0] in ('name', 'qualified_name', 'fully_qualified_name'):
                            t = _clean_type_name(get_text(child, code_bytes))
                            break
                elif rhs[0] == 'variable_name':
                    t = _clean_type_name(param_types.get(get_text(rhs, code_bytes)))
                if prop in assigned and assigned[prop] != t:
                    assigned[prop] = None
                else:
                    assigned[prop] = t
        stack.extend(n[3])
    for prop, t in assigned.items():
        if t:
            types[prop] = t
    return types


def qualify_type_name(name: str, current_ns: str, aliases: Dict[str, str]) -> str:
    """
    Fully qualified `\\Name` for a type written in one file, using that file's
    namespace and imports. Property types are stored qualified because a subclass
    in another file -- with other imports -- is what reads them in pass 2.
    """
    if name.startswith('\\'):
        return name
    first, _, rest = name.partition('\\')
    target = aliases.get(first)
    if target is None:
        lowered = first.lower()
        target = next((v for k, v in aliases.items()
                       if k.lower() == lowered and not k.startswith(('func:', 'const:'))), None)
    if target is not None:
        return '\\' + (f"{target}\\{rest}" if rest else target).lstrip('\\')
    return f"\\{current_ns}\\{name}" if current_ns else f"\\{name}"


def qualify_typed(t: str, ns: str, aliases: Dict[str, str]) -> str:
    """qualify_type_name() for a typed_with_element() type: base and element both."""
    base, elem = split_element(t)
    if elem is None:
        return qualify_type_name(t, ns, aliases)
    elem = qualify_type_name(elem, ns, aliases)
    return f"{qualify_type_name(base, ns, aliases) if base else ARRAY_OF}<{elem}>"


# Expressions whose value receiver_desc() can describe for pass 2.
RECEIVER_EXPR_NODES = (
    'member_call_expression', 'nullsafe_member_call_expression', 'scoped_call_expression',
    'function_call_expression', 'parenthesized_expression', 'object_creation_expression',
    'member_access_expression', 'nullsafe_member_access_expression',
    'binary_expression', 'conditional_expression',
)
_NAME_NODES = ('name', 'qualified_name', 'fully_qualified_name')


def receiver_desc(node: ASTNode, code_bytes: bytes, line_offsets: List[int],
                  current_class: Optional[str], param_types: Dict[str, str],
                  var_types: Dict[str, List[Tuple[int, Tuple]]],
                  prop_types: Dict[str, str], depth: int = 0) -> Optional[Tuple]:
    """
    What pass 2 needs to type the object an expression evaluates to, as nested
    plain tuples (they cross the process pool):
      ('class', Name)                  a known class: `new X`, `$this`, a typed
                                       parameter or variable (Name as written)
      ('container', Abstract, Via)     an object out of the container
      ('prop', Recv, '$p', Declared)   a property of Recv (Declared: this class's
                                       own type for `$this->p`, as written)
      ('call', Recv, Method, NullArgs) what Recv->Method() / Recv::Method() returns
                                       (`user`/`guard` add a 5th: _guard_arg)
      ('func', Name, NullArgs)         what a function returns (NullArgs: _null_args;
                                       `auth` adds a 4th: _guard_arg)
      ('parent',)                      the parent class (`parent::m()` as receiver)
    Closure and scope parameters add ('query', Recv), ('rel_query', Recv, 'a.b')
    and ('scope', Class, Declared): see _closure_arg_types, _scope_query_seed.
    Collection elements (`foreach`, callbacks) add ('elem', Recv, Prior),
    ('chunk', Recv, Prior) and ('or', Desc, Prior): see collect_local_var_types.
    Docblock element types add ('of', Base, Elem) -- Base None for an
    array -- and ('with_elem', Desc, Elem): Desc's type holding Elem elements.
    `a ?? b`, `a ?: b` and `c ? a : b` are ('either', A, B): typed when
    both sides agree; a `null` or `[]` side stands for the other one.
    None when nothing is known about it.
    """
    if depth > 40:
        return None
    ntype = node[0]

    def sub(child: Optional[ASTNode]) -> Optional[Tuple]:
        if child is None:
            return None
        return receiver_desc(child, code_bytes, line_offsets, current_class, param_types,
                             var_types, prop_types, depth + 1)

    # `$this` in a Livewire view is the component rendering it.
    this_cls = ('class', '\\' + current_class) if current_class else \
        (('viewvar', '$this') if VIEW_SCOPE in param_types else None)
    if ntype == 'parenthesized_expression':
        return sub(next((c for c in node[3] if c[0] not in ('(', ')')), None))
    if ntype == 'object_creation_expression':
        name = next((c for c in node[3] if c[0] in _NAME_NODES), None)
        if name is None:
            return None
        text = get_text(name, code_bytes)
        if text.lower() in ('self', 'static'):
            return this_cls
        return None if text.lower() == 'parent' else ('class', text)
    if ntype == 'variable_name':
        text = get_text(node, code_bytes)
        if text == '$this':
            return this_cls
        return _var_desc(text, get_line(node[1], line_offsets), param_types, var_types)
    if ntype == 'binary_expression':
        if len(node[3]) == 3 and node[3][1][0] == '??':
            return _either_desc(node[3][0], node[3][2], sub)
        return None
    if ntype == 'conditional_expression':
        branches = [c for c in node[3] if c[0] not in ('?', ':', 'comment')]
        if len(branches) in (2, 3):  # `a ?: b`, `c ? a : b`
            return _either_desc(branches[-2], branches[-1], sub)
        return None
    if ntype in CONTAINER_LOOKUP_NODES:
        lookup = container_lookup(node, code_bytes, current_class)
        if lookup is not None:
            return ('container', lookup[0], lookup[1])
    if ntype in ('member_access_expression', 'nullsafe_member_access_expression'):
        if len(node[3]) < 3 or node[3][2][0] != 'name':
            return None
        obj = node[3][0]
        recv = sub(obj)
        if recv is None:
            return None
        prop = '$' + get_text(node[3][2], code_bytes)
        own = obj[0] == 'variable_name' and get_text(obj, code_bytes) == '$this'
        return ('prop', recv, prop, prop_types.get(prop) if own else None)
    if ntype in ('member_call_expression', 'nullsafe_member_call_expression'):
        m_name = _call_name_after(node, '->', code_bytes)
        recv = sub(node[3][0]) if m_name and node[3] else None
        if recv is None:
            return None
        if m_name.lower() in AUTH_GUARD_METHODS:
            return ('call', recv, m_name, _null_args(node), _guard_arg(node, code_bytes))
        return ('call', recv, m_name, _null_args(node))
    if ntype == 'scoped_call_expression':
        m_name = _call_name_after(node, '::', code_bytes)
        scope = node[3][0] if node[3] else None
        if not m_name or scope is None or scope[0] not in _NAME_NODES + ('relative_scope',):
            return None
        text = get_text(scope, code_bytes)
        if text.lower() in ('self', 'static'):
            recv = this_cls
        elif text.lower() == 'parent':
            recv = ('parent',) if current_class else None
        else:
            recv = ('class', text)
        if recv is None:
            return None
        if m_name.lower() in AUTH_GUARD_METHODS:
            return ('call', recv, m_name, _null_args(node), _guard_arg(node, code_bytes))
        return ('call', recv, m_name, _null_args(node))
    if ntype == 'function_call_expression':
        fn = node[3][0] if node[3] else None
        if fn is not None and fn[0] in _NAME_NODES:
            name = get_text(fn, code_bytes)
            if name.lstrip('\\').lower() == 'auth':
                return ('func', name, _null_args(node), _guard_arg(node, code_bytes))
            return ('func', name, _null_args(node))
    return None


def _neutral_side(node: ASTNode) -> bool:
    """`null` or an empty array: a fallback that adds no type of its own (`$posts ?? []`)."""
    if node[0] == 'null':
        return True
    return node[0] == 'array_creation_expression' \
        and all(c[0] in ('[', ']', 'array', '(', ')') for c in node[3])


def _either_desc(left: ASTNode, right: ASTNode, sub) -> Optional[Tuple]:
    """('either', A, B) for two values an expression may take; see receiver_desc."""
    sides = [n for n in (left, right) if not _neutral_side(n)]
    if not sides:
        return None
    descs = [sub(n) for n in sides]
    if any(d is None for d in descs):
        return None
    if len(descs) == 1 or descs[0] == descs[1]:
        return descs[0]
    return ('either', descs[0], descs[1])


def _var_desc(var: str, line: int, param_types: Dict[str, str],
              var_types: Dict[str, List[Tuple[int, Tuple]]]) -> Optional[Tuple]:
    """
    receiver_desc() of a variable other than `$this` at `line`. In a Blade view a
    variable nothing here assigns is ('viewvar', '$name'): what the code rendering
    the view passes it, typed in pass 2 (see HierarchyResolver.view_var_type).
    """
    if var in param_types:
        base, elem = split_element(param_types[var])
        return ('of', base, elem) if elem else ('class', base)
    desc = lookup_var_type(var_types, var, line)
    if desc is None:
        return ('viewvar', var) if VIEW_SCOPE in param_types else None
    if desc[0] in ('class', 'container'):
        return desc
    return desc[1] if desc[0] == 'chain' else None


def _guard_arg(call: ASTNode, code_bytes: bytes) -> Optional[str]:
    """
    The guard a `user()` / `guard()` / `auth()` call names: '' for the default
    (no argument, or a literal `null`), the name for a string literal, None
    when it is not knowable.
    """
    args = get_child_by_type(call, 'arguments')
    first = next((a for a in (args[3] if args else []) if a[0] not in ('(', ')', ',')), None)
    if first is None:
        return ''
    if first[0] != 'argument' or not first[3] or first[3][0][0] in ('name', 'variadic_unpacking'):
        return None
    if first[3][-1][0] == 'null':
        return ''
    return _string_literal(first[3][-1], code_bytes)


def _null_args(call: ASTNode) -> Optional[Tuple[bool, ...]]:
    """
    Per positional argument of a call, whether it is a literal `null`; None when
    positions are not knowable (a named argument, `...$args`, `f(...)`).
    """
    args = get_child_by_type(call, 'arguments')
    out: List[bool] = []
    for a in (args[3] if args else []):
        if a[0] in ('(', ')', ','):
            continue
        if a[0] != 'argument' or not a[3] or a[3][0][0] in ('name', 'variadic_unpacking'):
            return None
        out.append(a[3][-1][0] == 'null')
    return tuple(out)


def _prior_desc(var_types: Dict[str, List[Tuple[int, Tuple]]], var: str, line: int
                ) -> Optional[Tuple]:
    """What receiver_desc() said about `var` at `line` before an element typed it."""
    entry = lookup_var_type(var_types, var, line)
    if entry is None:
        return None
    return entry[1] if entry[0] == 'chain' else entry


def _has_elem(desc: Any) -> bool:
    """`desc` depends on a collection element (an ('elem'/'chunk', ...) descriptor)."""
    if not isinstance(desc, tuple) or not desc:
        return False
    return desc[0] in ('elem', 'chunk') or any(_has_elem(d) for d in desc[1:])


def collect_local_var_types(
    body_node: ASTNode,
    code_bytes: bytes,
    line_offsets: List[int],
    current_class: Optional[str],
    prop_types: Optional[Dict[str, str]] = None,
    param_types: Optional[Dict[str, str]] = None,
    seed: Optional[Dict[str, List[Tuple[int, Tuple]]]] = None,
) -> Dict[str, List[Tuple[int, Tuple]]]:
    """
    Pre-scans a function body for local receiver types.

    Returns {'$var': [(line, descriptor), ...]} sorted by line, where descriptor
    is either ('class', Name) for a directly known type, ('container', Abstract,
    Via) for an object taken out of the Laravel container (see container_lookup),
    or ('chain', Desc) for a value pass 2 types from declared return types (Desc
    as built by receiver_desc).

    Assignments are recorded with their line so a call site can consult the most
    recent preceding assignment rather than a single whole-body guess. This is a
    flow-insensitive approximation (a branch's assignment leaks past the branch),
    which is the usual trade-off for a tool at this altitude.

    Analysis of one large legacy index showed 62,427 of 125,006 unresolved edges (50%)
    were exactly `$localVar->method()`, which is what this recovers.
    """
    var_types: Dict[str, List[Tuple[int, Tuple]]] = dict(seed) if seed else {}
    # Line of each variable's latest `@var` tag: it outranks a type inferred
    # from the call on the next line (`/** @var Foo $x */ $x = mystery();`).
    doc_lines: Dict[str, int] = {}
    # Line and element of each variable's latest array-of tag (`@var Foo[] $x`):
    # it adds an element to whatever the variable is, see ('with_elem', ...).
    elem_docs: Dict[str, Tuple[int, str]] = {}

    def record(var: str, line: int, desc: Tuple) -> None:
        var_types.setdefault(var, []).append((line, desc))

    stack = [body_node]
    while stack:
        n = stack.pop()
        ntype = n[0]

        if ntype == 'comment':
            text = get_text(n, code_bytes)
            if '@var' in text:
                line = get_line(n[2], line_offsets)
                m = VAR_DOC_A.search(text)
                if m:
                    t = _clean_type_name(m.group(1))
                    if t:
                        record(m.group(2), line, ('class', t))
                        doc_lines[m.group(2)] = line
                else:
                    m = VAR_DOC_B.search(text)
                    if m:
                        t = _clean_type_name(m.group(2))
                        if t:
                            record(m.group(1), line, ('class', t))
                            doc_lines[m.group(1)] = line
                for m in VAR_DOC_TAG.finditer(text):
                    # `@var Foo[] $x`, `@var Collection<int, Foo> $x`.
                    written = read_doc_type(text, m.end())
                    after = _DOC_VAR_AFTER.match(text, m.end() + len(written))
                    if not after or after.group(1) or not ('[' in written or '<' in written):
                        continue
                    base, elem = split_element(typed_with_element(None, written))
                    var = after.group(2)
                    if elem is None or base == 'static':
                        continue
                    if base is not None:
                        record(var, line, ('chain', ('of', base, elem)))
                        doc_lines[var] = line
                    else:
                        record(var, line, ('chain', ('with_elem',
                                                     _prior_desc(var_types, var, line), elem)))
                        elem_docs[var] = (line, elem)

        elif ntype == 'assignment_expression':
            var = _assigned_var_name(n, code_bytes)
            rhs = _assignment_rhs(n)
            if var and rhs:
                line = get_line(n[1], line_offsets)
                rtype = rhs[0]
                lookup = (container_lookup(rhs, code_bytes, current_class)
                          if rtype in CONTAINER_LOOKUP_NODES else None)

                if lookup is not None:
                    # `$events = app('events');` / `$svc = $this->app->make(Svc::class);`
                    record(var, line, ('container', lookup[0], lookup[1]))

                elif rtype == 'object_creation_expression':
                    for child in rhs[3]:
                        if child[0] in ('name', 'qualified_name', 'fully_qualified_name'):
                            t = _clean_type_name(get_text(child, code_bytes))
                            if t:
                                record(var, line, ('class', t))
                            break

                elif rtype == 'clone_expression':
                    for child in rhs[3]:
                        if child[0] == 'variable_name':
                            src_var = get_text(child, code_bytes)
                            prior = var_types.get(src_var)
                            if prior:
                                record(var, line, prior[-1][1])
                            break

                elif rtype in RECEIVER_EXPR_NODES:
                    # `$x = Foo::make();`, `$q = $this->repo->query();`, `$d = now();`:
                    # typed in pass 2 from the declared return types along the way.
                    desc = receiver_desc(rhs, code_bytes, line_offsets, current_class,
                                         param_types or {}, var_types, prop_types or {})
                    if desc is not None and rtype in ('binary_expression', 'conditional_expression') \
                            and re.search(re.escape(var) + r'\b', get_text(rhs, code_bytes)):
                        # `$ids = $ids instanceof X ? $ids->toArray() : $ids`: recorded at
                        # this line it would type the calls in its own branches.
                        desc = None
                    elif desc is not None and rtype in ('binary_expression',
                                                        'conditional_expression'):
                        # Previously these were not recorded and the variable kept what
                        # it was: that stays the fallback when the sides do not agree.
                        prior = _prior_desc(var_types, var, line) or (
                            ('viewvar', var) if VIEW_SCOPE in (param_types or {}) else None)
                        desc = ('or', desc, prior) if prior is not None else desc
                    if desc is not None and doc_lines.get(var, -2) < line - 1:
                        if _has_elem(desc):
                            # Previously an element was unknown and left `var` as it
                            # was: keep that as the fallback (see 'elem').
                            prior = _prior_desc(var_types, var, line)
                            desc = ('or', desc, prior) if prior is not None else desc
                        if line - 1 <= elem_docs.get(var, (-2,))[0] <= line:
                            # `/** @var Foo[] $rows */ $rows = $db->fetchAll();`
                            desc = ('with_elem', desc, elem_docs[var][1])
                        record(var, line, desc if desc[0] in ('class', 'container')
                               else ('chain', desc))

        elif ntype == 'catch_clause':
            # `catch (\Exception $e)`; a multi-catch `A | B $e` names no single type.
            types = get_child_by_type(n, 'type_list')
            var = get_child_by_type(n, 'variable_name')
            named = [c for c in (types[3] if types else []) if c[0] == 'named_type']
            if var is not None and len(named) == 1 and named[0][3]:
                t = _clean_type_name(get_text(named[0][3][0], code_bytes))
                if t:
                    record(get_text(var, code_bytes), get_line(n[1], line_offsets), ('class', t))

        elif ntype == 'foreach_statement':
            # `foreach ($posts as $post)` / `as $id => &$post`: ('elem', Collection).
            parts = [c for c in n[3] if c[0] not in ('foreach', '(', ')', 'as')]
            value = parts[1] if len(parts) > 1 else None
            if value is not None and value[0] == 'pair':
                value = value[3][-1]
            if value is not None and value[0] == 'by_ref':
                value = get_child_by_type(value, 'variable_name')
            if value is not None and value[0] == 'variable_name' \
                    and parts[0][0] in RECEIVER_EXPR_NODES + ('variable_name',):
                var = get_text(value, code_bytes)
                coll = receiver_desc(parts[0], code_bytes, line_offsets, current_class,
                                     param_types or {}, var_types, prop_types or {})
                # An `@var` tag on the variable above the loop outranks the collection.
                if coll is not None and var not in doc_lines:
                    line = get_line(n[1], line_offsets)
                    record(var, line, ('chain', ('elem', coll,
                                                 _prior_desc(var_types, var, line))))

        elif ntype in ('anonymous_function', 'arrow_function'):
            # `function (Builder $q)`: a declared closure parameter.
            line = get_line(n[1], line_offsets)
            for var, t in extract_param_types(n, code_bytes).items():
                t = _clean_type_name(t)
                if t:
                    record(var, line, ('class', t))

        elif ntype in ('member_call_expression', 'nullsafe_member_call_expression',
                       'scoped_call_expression'):
            for closure, var, desc in _closure_arg_types(
                    n, code_bytes, line_offsets, current_class, param_types or {},
                    var_types, prop_types or {}):
                line = get_line(closure[1], line_offsets)
                if desc[0] in ('elem', 'chunk'):
                    desc = desc + (_prior_desc(var_types, var, line),)
                record(var, line, desc if desc[0] == 'class' else ('chain', desc))

        for c in reversed(n[3]):
            stack.append(c)

    for entries in var_types.values():
        entries.sort(key=lambda e: e[0])
    return var_types


# Nested scopes whose `return` belongs to someone else.
_NESTED_SCOPE_NODES = ('anonymous_function', 'arrow_function', 'function_definition',
                       'method_declaration', 'class_declaration', 'object_creation_expression')
# `return null;` / `return false;`: the failure branch of `Foo|false`, like a declared type.
_NO_OBJECT_RETURNS = ('null', 'boolean')
MAX_INFERRED_RETURNS = 8
MAX_INFERRED_DEPTH = 16


def _as_tuples(value: Any) -> Any:
    """A descriptor read back from JSON: lists become the tuples pass 1 built."""
    return tuple(_as_tuples(v) for v in value) if isinstance(value, list) else value


def inferred_return(body: ASTNode, code_bytes: bytes, line_offsets: List[int],
                    current_class: Optional[str], param_types: Dict[str, str],
                    var_types: Dict[str, List[Tuple[int, Tuple]]],
                    prop_types: Dict[str, str], ns: str, aliases: Dict[str, str]
                    ) -> Optional[str]:
    """
    Return type of a method or function that declares none, from its `return`
    statements: 'static' for `return $this;` / `new static`, else a JSON object
    {"ns", "cls", "a": imports the descriptors name, "r": [receiver_desc...]}
    that pass 2 types lazily (HierarchyResolver.inferred_type). None when a
    return gives an object nothing is known about (an array, an untyped
    variable): one unknown branch makes the whole guess unsafe.
    """
    descs: List[Tuple] = []
    stack = list(reversed(body[3]))
    while stack:
        n = stack.pop()
        if n[0] in _NESTED_SCOPE_NODES:
            if n[0] == 'object_creation_expression':
                stack.extend(c for c in n[3] if c[0] == 'arguments')
            continue
        if n[0] != 'return_statement':
            stack.extend(reversed(n[3]))
            continue
        expr = next((c for c in n[3] if c[0] not in ('return', ';', 'comment')), None)
        if expr is None or expr[0] in _NO_OBJECT_RETURNS:
            continue
        desc = receiver_desc(expr, code_bytes, line_offsets, current_class, param_types,
                             var_types, prop_types) if (
            expr[0] in RECEIVER_EXPR_NODES or expr[0] == 'variable_name') else None
        if desc is None or desc[0] == 'container':
            return None
        if desc not in descs:
            descs.append(desc)
        if len(descs) > MAX_INFERRED_RETURNS:
            return None
    if not descs:
        return None
    this_cls = ('class', '\\' + current_class) if current_class else None
    if this_cls is not None and descs == [this_cls]:
        return 'static'
    names: Set[str] = set()

    def walk(d: Any) -> None:
        if isinstance(d, tuple):
            if d and d[0] in ('class', 'func') and isinstance(d[1], str):
                names.add(d[1].lstrip('\\').split('\\')[0].lower())
            elif d and d[0] == 'prop' and d[3]:
                names.add(d[3].lstrip('\\').split('\\')[0].lower())
            for x in d:
                walk(x)
    walk(tuple(descs))
    used = {k: v for k, v in aliases.items()
            if k.split(':', 1)[-1].lower() in names}
    return json.dumps({'ns': ns, 'cls': current_class, 'a': used, 'r': descs},
                      separators=(',', ':'))


def _closure_first_param(node: ASTNode, code_bytes: bytes) -> Optional[str]:
    """`$q` of `function ($q, ...)` / `fn ($q) => ...` when it declares no type."""
    params = get_child_by_type(node, 'formal_parameters')
    first = next((p for p in (params[3] if params else []) if p[0] == 'simple_parameter'),
                 None)
    if first is None or any(c[0] in TYPE_NODE_TYPES for c in first[3]):
        return None
    var = get_child_by_type(first, 'variable_name')
    return get_text(var, code_bytes) if var else None


def _scope_query_seed(method: ASTNode, class_fqn: str, line: int,
                      param_types: Dict[str, str], code_bytes: bytes
                      ) -> Optional[Dict[str, List[Tuple[int, Tuple]]]]:
    """
    `scopeActive($query)` / `scopeActive(Builder $query)`: on a model, the first
    parameter is a query on that model -- which `Builder` alone does not say.
    Recorded as ('scope', Class, Declared) for pass 2, Declared being the type
    written on the parameter (used when the class turns out not to be a model),
    and taken out of `param_types`. Returns the var_types seed, or None.
    """
    params = get_child_by_type(method, 'formal_parameters')
    first = next((p for p in (params[3] if params else []) if p[0] == 'simple_parameter'),
                 None)
    var = get_child_by_type(first, 'variable_name') if first else None
    if var is None:
        return None
    name = get_text(var, code_bytes)
    declared = split_element(param_types.pop(name, None))[0]
    return {name: [(line, ('chain', ('scope', '\\' + class_fqn, declared)))]}


def _closure_arg_types(call: ASTNode, code_bytes: bytes, line_offsets: List[int],
                       current_class: Optional[str], param_types: Dict[str, str],
                       var_types: Dict[str, List[Tuple[int, Tuple]]],
                       prop_types: Dict[str, str]) -> List[Tuple[ASTNode, str, Tuple]]:
    """
    (closure, '$param', descriptor) for each closure argument of a query-builder
    call whose first parameter is untyped (see CLOSURE_SELF_METHODS & co.).
    Descriptors beyond receiver_desc()'s: ('query', Recv) -- a query on Recv's
    model; ('rel_query', Recv, 'rel.path') -- a query on the related model.
    """
    sep = '::' if call[0] == 'scoped_call_expression' else '->'
    name = _call_name_after(call, sep, code_bytes)
    method = name.lower() if name else ''
    element = method in ELEMENT_CLOSURE_METHODS or method in CHUNK_CLOSURE_METHODS
    if not (element or method in CLOSURE_SELF_METHODS or method in CLOSURE_NESTED_METHODS
            or method in CLOSURE_RELATION_METHODS or method in CLOSURE_JOIN_METHODS
            or method in CLOSURE_SUBQUERY_METHODS):
        return []
    args = _call_arguments(call)
    closures = [a for a in args if a[0] in ('anonymous_function', 'arrow_function')]
    if element:
        # ('elem', Recv) / ('chunk', Recv): typed in pass 2 only when Recv is a
        # collection (or builder) of a known model.
        whole = receiver_desc(call, code_bytes, line_offsets, current_class, param_types,
                              var_types, prop_types) if closures else None
        if whole is None or whole[0] != 'call':
            return []
        recv = whole[1]
        kind = 'chunk' if method in CHUNK_CLOSURE_METHODS else 'elem'
        return [(c, var, (kind, recv)) for c in closures
                for var in [_closure_first_param(c, code_bytes)] if var]
    arrays = ([a for a in args if a[0] == 'array_creation_expression']
              if method in CLOSURE_RELATION_METHODS else [])
    if not closures and not arrays:
        return []
    whole = receiver_desc(call, code_bytes, line_offsets, current_class, param_types,
                          var_types, prop_types)
    recv = whole[1] if whole is not None and whole[0] == 'call' else None

    out: List[Tuple[ASTNode, str, Tuple]] = []

    def add(closure: ASTNode, desc: Optional[Tuple]) -> None:
        var = _closure_first_param(closure, code_bytes) if desc is not None else None
        if var:
            out.append((closure, var, desc))

    if method in CLOSURE_RELATION_METHODS:
        if recv is None and method not in CLOSURE_RELATION_ONLY:
            return []
        relation = _string_literal(args[0], code_bytes) if args else None
        for closure in closures:
            add(closure, ('rel_query', recv, relation) if relation else None)
        for arr in arrays:
            # `with(['posts' => function ($q) {...}, 'tags'])`
            for el in arr[3]:
                if el[0] != 'array_element_initializer' or len(el[3]) != 3:
                    continue
                key, _, value = el[3]
                relation = _string_literal(key, code_bytes)
                if relation and value[0] in ('anonymous_function', 'arrow_function'):
                    add(value, ('rel_query', recv, relation))
        return out
    if method in CLOSURE_JOIN_METHODS:
        desc: Optional[Tuple] = ('class', '\\' + JOIN_CLAUSE)
    elif method in CLOSURE_SUBQUERY_METHODS:
        desc = ('class', '\\' + QUERY_BUILDER)
    elif method in CLOSURE_SELF_METHODS:
        desc = recv
    else:
        desc = ('query', recv) if recv is not None else None
    for closure in closures:
        add(closure, desc)
    return out


def relation_name_edges(call: ASTNode, from_fqn: str, current_class: Optional[str],
                        current_ns: str, aliases: Dict[str, str], file_rel_path: str,
                        code_bytes: bytes, line_offsets: List[int],
                        param_types: Dict[str, str],
                        var_types: Dict[str, List[Tuple[int, Tuple]]],
                        prop_types: Dict[str, str]) -> List[RawEdge]:
    """
    `Post::with('comments.author')`, `$q->whereHas('tags')`, `$posts->load([...])`:
    one 'relation_name' row per path segment. method_name is the path up
    to that segment (`comments.author`), via_method the lower-cased call; pass 2
    keeps the rows whose receiver turns out to be Eloquent (relation_name_target).
    """
    sep = '::' if call[0] == 'scoped_call_expression' else '->'
    name = _call_name_after(call, sep, code_bytes)
    method = name.lower() if name else ''
    if method not in RELATION_NAME_VARIADIC and method not in RELATION_NAME_FIRST:
        return []
    args = _call_arguments(call)
    if method in RELATION_NAME_FIRST:
        args = args[:1]
    strings: List[ASTNode] = []
    for arg in args:
        if arg[0] != 'array_creation_expression':
            strings.append(arg)
            continue
        for el in arg[3]:   # `['posts', 'tags' => fn ($q) ...]`
            if el[0] == 'array_element_initializer' and el[3]:
                strings.append(el[3][0])
    found: List[Tuple[ASTNode, str]] = []
    for s in strings:
        text = _string_literal(s, code_bytes)
        # `posts:id,title` selects columns; `posts as recent_count` aliases a count.
        path = re.split(r'\s+as\s+', text.split(':', 1)[0], flags=re.I)[0].strip() \
            if text else ''
        if path and re.fullmatch(r'\w+(\.\w+)*', path):
            found.append((s, path))
    if not found:
        return []
    whole = receiver_desc(call, code_bytes, line_offsets, current_class, param_types,
                          var_types, prop_types)
    if whole is None or whole[0] != 'call':
        return []
    out: List[RawEdge] = []
    for s, path in found:
        raw = f"{name}({get_text(s, code_bytes)})"
        segments = path.split('.')
        for i in range(len(segments)):
            out.append(RawEdge(
                from_fqn=from_fqn,
                to_fqn=None,
                edge_type='CALLS',
                raw_expression=raw,
                file=file_rel_path,
                line=get_line(s[1], line_offsets),
                kind='relation_name',
                method_name='.'.join(segments[:i + 1]),
                current_class=current_class,
                current_ns=current_ns,
                file_aliases=aliases,
                via_method=method,
                receiver=whole[1]
            ))
    return out


# ---- Events, jobs, policies ----------------------------------------------
# Registrations are `bindings` rows: 'listen' (event -> `Listener::method`, from
# `$listen` and `Event::listen`), 'listen_found' (the same, discovered from a
# `handle*`/`__invoke` method's first parameter in `app/Listeners`), 'policy'
# (model -> policy, from `$policies` and `Gate::policy`) and 'gate' (ability ->
# `Class::method`, from `Gate::define`). Call sites are raw edges pass 2 turns
# into one CALLS edge per listener ('dispatch') or into the policy method ('ability').
EVENT_FACADES = frozenset(('event', 'illuminate\\support\\facades\\event'))
BUS_FACADES = frozenset(('bus', 'illuminate\\support\\facades\\bus'))
GATE_FACADES = frozenset(('gate', 'illuminate\\support\\facades\\gate'))
EVENT_DISPATCHABLE = 'Illuminate\\Foundation\\Events\\Dispatchable'
BUS_DISPATCHABLE = 'Illuminate\\Foundation\\Bus\\Dispatchable'
# `OrderPlaced::dispatch($order)`: an event or a job, by the Dispatchable trait it uses.
STATIC_DISPATCH_METHODS = frozenset((
    'dispatch', 'dispatchif', 'dispatchunless', 'dispatchsync', 'dispatchnow',
    'dispatchafterresponse',
))
JOB_DISPATCH_FUNCTIONS = frozenset(('dispatch', 'dispatch_sync', 'dispatch_now'))
BUS_DISPATCH_METHODS = frozenset((
    'dispatch', 'dispatchsync', 'dispatchnow', 'dispatchtoqueue', 'dispatchafterresponse',
))
# `$this->authorize('update', $post)`, `$user->can(...)`, `Gate::allows(...)`: the
# ability is the first argument (the second for authorizeForUser), the model the next.
ABILITY_METHODS = frozenset((
    'authorize', 'authorizeforuser', 'can', 'cannot', 'cant', 'allows', 'denies', 'check',
    'inspect',
))
LISTENERS_DIR = re.compile(r'(?:^|/)app/Listeners/')


def _callable_spec(node: ASTNode, code_bytes: bytes, current_class: Optional[str],
                   ns: str, aliases: Dict[str, str]) -> Optional[str]:
    """
    `L::class`, `'L@m'`, `[L::class, 'm']` -> qualified `L::m` (`handle` when no
    method is named), or None. A class in a string is already fully qualified.
    """
    method = 'handle'
    if node[0] == 'array_creation_expression':
        els = [el[3][0] for el in node[3]
               if el[0] == 'array_element_initializer' and len(el[3]) == 1]
        method = _string_literal(els[1], code_bytes) if len(els) == 2 else None
        if not method:
            return None
        node = els[0]
    cls = _class_const_name(node, code_bytes)
    if cls is not None:
        if cls.lower() in ('self', 'static'):
            cls = '\\' + current_class if current_class else None
        elif cls.lower() == 'parent':
            cls = None
        cls = qualify_type_name(cls, ns, aliases) if cls else None
    else:
        text = _string_literal(node, code_bytes)
        if not text:
            return None
        cls, _, at = text.partition('@')
        method = at or method
    if not cls or not re.fullmatch(r'\\?[A-Za-z_]\w*(\\[A-Za-z_]\w*)*', cls) \
            or not re.fullmatch(r'\w+', method):
        return None
    return f"{cls.lstrip(chr(92))}::{method}"


def _class_arg(node: ASTNode, code_bytes: bytes, current_class: Optional[str],
               ns: str, aliases: Dict[str, str]) -> Optional[str]:
    """`X::class` or `'X'` -> qualified `X`, or None."""
    if node[0] == 'array_creation_expression':
        return None
    text = _string_literal(node, code_bytes)
    if text is not None and '@' in text:
        return None
    spec = _callable_spec(node, code_bytes, current_class, ns, aliases)
    return spec.rsplit('::', 1)[0] if spec else None


def class_registration_edges(class_fqn: str, body: ASTNode, code_bytes: bytes,
                             line_offsets: List[int], ns: str, aliases: Dict[str, str],
                             file_rel_path: str) -> List[RawEdge]:
    """
    A class's event and policy registrations: `$listen` ('listen' rows),
    `$policies` ('policy' rows) and, in `app/Listeners`, the events its public
    `handle*`/`__invoke` methods take ('listen_found', as Laravel's discovery).
    """
    out: List[RawEdge] = []
    discover = LISTENERS_DIR.search('/' + file_rel_path.replace('\\', '/')) is not None
    for member in body[3]:
        if member[0] == 'property_declaration':
            for pel in get_children_by_type(member, 'property_element'):
                pvar = get_child_by_type(pel, 'variable_name')
                name = get_text(pvar, code_bytes) if pvar else ''
                value = pel[3][-1] if len(pel[3]) >= 3 else None
                if name not in ('$listen', '$policies') or value is None \
                        or value[0] != 'array_creation_expression':
                    continue
                for key, val in _array_pairs(value):
                    abstract = _class_arg(key, code_bytes, class_fqn, ns, aliases)
                    if abstract is None:
                        continue
                    line = get_line(key[1], line_offsets)
                    if name == '$policies':
                        policy = _class_arg(val, code_bytes, class_fqn, ns, aliases)
                        if policy:
                            out.append(_view_registration('policy', abstract, policy,
                                                          class_fqn, file_rel_path, line))
                        continue
                    if val[0] != 'array_creation_expression':
                        continue
                    for el in val[3]:
                        if el[0] == 'array_element_initializer' and len(el[3]) == 1 \
                                and (spec := _callable_spec(el[3][0], code_bytes, class_fqn,
                                                            ns, aliases)) is not None:
                            out.append(_view_registration('listen', abstract, spec, class_fqn,
                                                          file_rel_path, line))
        elif discover and member[0] == 'method_declaration':
            m_name = get_child_by_type(member, 'name')
            name = get_text(m_name, code_bytes) if m_name else ''
            if not (name.lower().startswith('handle') or name.lower() == '__invoke'):
                continue
            mods = [get_text(c, code_bytes).lower() for c in member[3]
                    if c[0] in ('visibility_modifier', 'static_modifier')]
            if 'private' in mods or 'protected' in mods or 'static' in mods:
                continue
            params = get_child_by_type(member, 'formal_parameters')
            first = next((p for p in (params[3] if params else [])
                          if p[0] in ('simple_parameter', 'property_promotion_parameter')), None)
            types = [c for c in (first[3] if first else []) if c[0] in TYPE_NODE_TYPES]
            if not types:
                continue
            for t in re.split(r'\s*\|\s*', get_text(types[0], code_bytes).lstrip('?')):
                if t and t.lower() not in NON_CLASS_TYPES and t.lower() != 'object':
                    out.append(_view_registration(
                        'listen_found', qualify_type_name(t, ns, aliases).lstrip('\\'),
                        f"{class_fqn}::{name}", class_fqn, file_rel_path,
                        get_line(member[1], line_offsets)))
    return out


def laravel_dispatch_edges(call: ASTNode, from_fqn: str, current_class: Optional[str],
                           current_ns: str, aliases: Dict[str, str], file_rel_path: str,
                           code_bytes: bytes, line_offsets: List[int],
                           param_types: Dict[str, str],
                           var_types: Dict[str, List[Tuple[int, Tuple]]],
                           prop_types: Dict[str, str]) -> List[RawEdge]:
    """
    Pass-1 rows for one call:
    - 'dispatch' raw edges, scope_class = the event/job class as written,
      via_method 'event' (`event(new X)`, `Event::dispatch(new X)`), 'job'
      (`dispatch(new X)`, `Bus::dispatch(new X)`), 'static' (`X::dispatch()`,
      event or job by its trait) or 'either' (`->dispatch(new X)`);
    - 'ability' raw edges, method_name = the ability, receiver = the model
      argument's descriptor;
    - 'listen' / 'policy' / 'gate' bindings for `Event::listen`, `Gate::policy`,
      `Gate::define`.
    """
    ntype = call[0]
    scope_text = None
    if ntype == 'function_call_expression':
        fn = call[3][0] if call[3] else None
        if fn is None or fn[0] not in _NAME_NODES:
            return []
        name = get_text(fn, code_bytes).lstrip('\\')
    elif ntype == 'scoped_call_expression':
        name = _call_name_after(call, '::', code_bytes) or ''
        scope = call[3][0] if call[3] else None
        if scope is None or scope[0] not in _NAME_NODES + ('relative_scope',):
            return []
        scope_text = get_text(scope, code_bytes)
    else:
        name = _call_name_after(call, '->', code_bytes) or ''
    method = name.lower()
    facade = scope_text.lstrip('\\').lower() if scope_text else None
    args = _call_arguments(call)
    line = get_line(call[1], line_offsets)
    raw = get_text(call, code_bytes)

    def new_class(i: int) -> Optional[str]:
        node = args[i] if len(args) > i else None
        if node is None or node[0] != 'object_creation_expression':
            return None
        cls = next((c for c in node[3] if c[0] in _NAME_NODES), None)
        return get_text(cls, code_bytes) if cls is not None else None

    def dispatch(cls: Optional[str], via: str) -> List[RawEdge]:
        if not cls:
            return []
        if cls.lower() in ('self', 'static'):
            if not current_class:
                return []
            cls = '\\' + current_class
        elif cls.lower() == 'parent':
            return []
        return [RawEdge(from_fqn=from_fqn, to_fqn=None, edge_type='CALLS', raw_expression=raw,
                        file=file_rel_path, line=line, kind='dispatch', scope_class=cls,
                        current_class=current_class, current_ns=current_ns,
                        file_aliases=aliases, via_method=via)]

    if ntype == 'function_call_expression' and method.startswith(BLADE_MARKER):
        if method[len(BLADE_MARKER):] not in BLADE_ABILITY_DIRECTIVES:
            return []
        # Blade's `@can(...)` compiles to `app(Gate::class)->check(...)`.
        facade, method = 'gate', 'check'
        raw = '@' + name[len(BLADE_MARKER):] + raw[len(name):]
    elif ntype == 'function_call_expression':
        if method == 'event':
            return dispatch(new_class(0), 'event')
        if method in JOB_DISPATCH_FUNCTIONS:
            return dispatch(new_class(0), 'job')
        return []
    if facade in EVENT_FACADES:
        if method in ('dispatch', 'until'):
            return dispatch(new_class(0), 'event')
        if method == 'listen' and len(args) >= 2:
            event = _class_arg(args[0], code_bytes, current_class, current_ns, aliases)
            spec = _callable_spec(args[1], code_bytes, current_class, current_ns, aliases)
            if event and spec:
                return [_view_registration('listen', event, spec, from_fqn, file_rel_path, line)]
        return []
    if facade in BUS_FACADES:
        return dispatch(new_class(0), 'job') if method in BUS_DISPATCH_METHODS else []
    if facade in GATE_FACADES and len(args) >= 2:
        if method == 'policy':
            model = _class_arg(args[0], code_bytes, current_class, current_ns, aliases)
            policy = _class_arg(args[1], code_bytes, current_class, current_ns, aliases)
            if model and policy:
                return [_view_registration('policy', model, policy, from_fqn, file_rel_path,
                                           line)]
            return []
        if method == 'define':
            ability = _string_literal(args[0], code_bytes)
            spec = _callable_spec(args[1], code_bytes, current_class, current_ns, aliases) \
                if args[1][0] in ('array_creation_expression', 'string', 'encapsed_string') \
                else None
            if ability and spec:
                return [_view_registration('gate', ability, spec, from_fqn, file_rel_path, line)]
            return []
    if scope_text is not None and facade not in GATE_FACADES:
        return dispatch(scope_text, 'static') if method in STATIC_DISPATCH_METHODS else []
    if ntype != 'scoped_call_expression' and method in BUS_DISPATCH_METHODS:
        return dispatch(new_class(0), 'either')
    if method not in ABILITY_METHODS and not (facade in GATE_FACADES
                                              and method in ('any', 'none')):
        return []
    at = 1 if method == 'authorizeforuser' else 0
    first = args[at] if len(args) > at else None
    if first is not None and first[0] == 'array_creation_expression':
        # `Gate::any(['update', 'delete'], $post)`, `@canany([...], $post)`: each ability.
        abilities = [_string_literal(el[3][0], code_bytes) for el in first[3]
                     if el[0] == 'array_element_initializer' and len(el[3]) == 1]
    else:
        abilities = [_string_literal(first, code_bytes) if first is not None else None]
    abilities = [a for a in abilities if re.fullmatch(r'[\w.-]+', a or '')]
    if not abilities:
        return []
    model = args[at + 1] if len(args) > at + 1 else None
    if model is not None and model[0] == 'array_creation_expression':
        model = next((el[3][0] for el in model[3]
                      if el[0] == 'array_element_initializer' and len(el[3]) == 1), None)
    if model is None:
        # `Gate::allows('admin')`, `$user->can('admin')`: only a Gate::define ability.
        if facade in GATE_FACADES or method in ('can', 'cannot', 'cant', 'authorize'):
            return [RawEdge(from_fqn=from_fqn, to_fqn=None, edge_type='CALLS',
                            raw_expression=raw, file=file_rel_path, line=line, kind='ability',
                            method_name=ability, current_class=current_class,
                            current_ns=current_ns, file_aliases=aliases)
                    for ability in abilities]
        return []
    cls = _class_const_name(model, code_bytes)
    if cls is not None:
        desc: Optional[Tuple] = ('class', cls) if cls.lower() not in ('self', 'static', 'parent') \
            else (('class', '\\' + current_class) if current_class else None)
    else:
        desc = receiver_desc(model, code_bytes, line_offsets, current_class, param_types,
                             var_types, prop_types)
    if desc is None:
        return []
    return [RawEdge(from_fqn=from_fqn, to_fqn=None, edge_type='CALLS', raw_expression=raw,
                    file=file_rel_path, line=line, kind='ability', method_name=ability,
                    current_class=current_class, current_ns=current_ns, file_aliases=aliases,
                    receiver=desc) for ability in abilities]


def _call_name_after(node: ASTNode, sep: str, code_bytes: bytes) -> Optional[str]:
    """Returns the method name token following `->`/`?->`/`::` in a call node."""
    seps = ('->', '?->') if sep == '->' else ('::',)
    saw = False
    for c in node[3]:
        if c[0] in seps:
            saw = True
        elif saw:
            if c[0] == 'name':
                return get_text(c, code_bytes)
            return None
    return None


def lookup_var_type(
    var_types: Dict[str, List[Tuple[int, Tuple]]],
    var: str,
    line: int,
) -> Optional[Tuple]:
    """Most recent assignment to `var` at or before `line`."""
    entries = var_types.get(var)
    if not entries:
        return None
    # No early break: this is also called mid-collection, before the per-variable
    # lists have been sorted, so it must not assume ascending order.
    best_line = None
    best = None
    for ln, desc in entries:
        if ln <= line and (best_line is None or ln >= best_line):
            best_line, best = ln, desc
    return best


def _member_name(name_node: Optional[ASTNode], code_bytes: bytes) -> Optional[str]:
    """Method name of `$x->name()` when it is a literal name (not `$x->$m()`)."""
    if name_node is not None and name_node[0] == 'name':
        return get_text(name_node, code_bytes)
    return None


def extract_calls_from_body(
    body_node: ASTNode,
    from_fqn: str,
    current_class: Optional[str],
    current_ns: str,
    aliases: Dict[str, str],
    file_rel_path: str,
    code_bytes: bytes,
    line_offsets: List[int],
    param_types: Optional[Dict[str, str]] = None,
    var_types: Optional[Dict[str, List[Tuple[int, Tuple]]]] = None,
    prop_types: Optional[Dict[str, str]] = None
) -> List[RawEdge]:
    """Iteratively walks a function/method body to extract call sites."""
    calls: List[RawEdge] = []
    stack = [body_node]
    param_types = param_types or {}
    prop_types = prop_types or {}
    var_types = var_types if var_types is not None else {}
    table = binding_table_kind(from_fqn)
    tscope = TypeScope(code_bytes, line_offsets, current_class, current_ns, aliases,
                       param_types, var_types, prop_types, from_fqn, file_rel_path)
    written: Set[int] = set()

    while stack:
        n = stack.pop()
        ntype = n[0]
        n_children = n[3]

        if table is not None and ntype == 'array_creation_expression':
            calls.extend(binding_table_edges(n, table, from_fqn, current_class, current_ns,
                                             aliases, file_rel_path, code_bytes, line_offsets))

        if ntype in ('member_call_expression', 'nullsafe_member_call_expression',
                     'scoped_call_expression'):
            calls.extend(relation_name_edges(n, from_fqn, current_class, current_ns, aliases,
                                             file_rel_path, code_bytes, line_offsets,
                                             param_types, var_types, prop_types))
        if ntype in ('member_call_expression', 'nullsafe_member_call_expression',
                     'scoped_call_expression', 'function_call_expression'):
            calls.extend(laravel_dispatch_edges(n, from_fqn, current_class, current_ns, aliases,
                                                file_rel_path, code_bytes, line_offsets,
                                                param_types, var_types, prop_types))

        if ntype in ('member_call_expression', 'nullsafe_member_call_expression'):
            obj = n_children[0] if n_children else None
            name_node = None
            saw_arrow = False
            for c in n_children:
                if c[0] in ('->', '?->'):
                    saw_arrow = True
                elif saw_arrow and c[0] != 'arguments':
                    name_node = c
                    break

            raw = get_text(n, code_bytes)
            line = get_line(n[1], line_offsets)
            if name_node is not None and name_node[0] == 'name' \
                    and get_text(name_node, code_bytes).lower() in CONTAINER_BIND_METHODS:
                binding = container_binding_from_call(
                    n, get_text(name_node, code_bytes).lower(), from_fqn, current_class,
                    current_ns, aliases, file_rel_path, code_bytes, line)
                if binding is not None:
                    calls.append(binding)
            if name_node is not None and name_node[0] == 'name':
                m_low = get_text(name_node, code_bytes).lower()
                if m_low in VIEW_REGISTRATION_METHODS:
                    reg = view_registration(n, None, m_low, from_fqn, current_ns, aliases,
                                            file_rel_path, code_bytes, line)
                    if reg is not None:
                        calls.append(reg)
                elif m_low in ('view', 'markdown') \
                        and (ve := php_view_edge(n, from_fqn, file_rel_path, code_bytes,
                                                 line)) is not None:
                    calls.append(ve)
                    if (vd := php_view_data(n, 1, tscope, line)) is not None:
                        calls.append(vd)
                elif m_low in ('composer', 'creator', 'share') and obj is not None \
                        and obj[0] == 'function_call_expression' and obj[3] \
                        and get_text(obj[3][0], code_bytes).lstrip('\\').lower() == 'view' \
                        and not _call_arguments(obj):
                    calls.extend(view_composer_rows(n, m_low, tscope, line))
                elif _is_with_name(get_text(name_node, code_bytes)) \
                        and (vd := view_with_data(n, get_text(name_node, code_bytes), tscope,
                                                  line)) is not None:
                    calls.append(vd)
                elif m_low in ROUTE_NAME_METHODS and obj is not None \
                        and obj[0] == 'function_call_expression' and obj[3] \
                        and obj[3][0][0] in ('name', 'qualified_name', 'fully_qualified_name') \
                        and get_text(obj[3][0], code_bytes).lstrip('\\').lower() \
                        in ROUTE_NAME_RECEIVERS \
                        and (re_ := route_name_edge(n, 'method', from_fqn, file_rel_path,
                                                    code_bytes, line)) is not None:
                    calls.append(re_)
                elif m_low == 'redirectroute' and obj is not None \
                        and get_text(obj, code_bytes) == '$this' \
                        and (re_ := route_name_edge(n, 'method', from_fqn, file_rel_path,
                                                    code_bytes, line)) is not None:
                    calls.append(re_)

            if obj and obj[0] == 'variable_name':
                var_text = get_text(obj, code_bytes)
                if var_text == '$this':
                    if name_node and name_node[0] == 'name':
                        m_name = get_text(name_node, code_bytes)
                        calls.append(RawEdge(
                            from_fqn=from_fqn,
                            to_fqn=None,
                            edge_type='CALLS',
                            raw_expression=raw,
                            file=file_rel_path,
                            line=line,
                            kind='this_method',
                            method_name=m_name,
                            current_class=current_class,
                            current_ns=current_ns,
                            file_aliases=aliases
                        ))
                    else:
                        calls.append(RawEdge(
                            from_fqn=from_fqn,
                            to_fqn=None,
                            edge_type='DYNAMIC_UNRESOLVED',
                            raw_expression=raw,
                            file=file_rel_path,
                            line=line,
                            kind='dynamic'
                        ))
                elif name_node and name_node[0] == 'name' \
                        and (param_class := _param_class(param_types, var_text)) is not None:
                    m_name = get_text(name_node, code_bytes)
                    calls.append(RawEdge(
                        from_fqn=from_fqn,
                        to_fqn=None,
                        edge_type='CALLS',
                        raw_expression=raw,
                        file=file_rel_path,
                        line=line,
                        kind='param_var',
                        scope_class=param_class,
                        method_name=m_name,
                        current_class=current_class,
                        current_ns=current_ns,
                        file_aliases=aliases
                    ))
                elif name_node is not None and name_node[0] == 'name' \
                        and (desc := lookup_var_type(var_types, var_text, line)) is not None:
                    m_name = get_text(name_node, code_bytes)
                    if desc[0] == 'container':
                        calls.append(RawEdge(
                            from_fqn=from_fqn,
                            to_fqn=None,
                            edge_type='CALLS',
                            raw_expression=raw,
                            file=file_rel_path,
                            line=line,
                            kind='container',
                            scope_class=desc[1],
                            method_name=m_name,
                            current_class=current_class,
                            current_ns=current_ns,
                            file_aliases=aliases,
                            via_method=desc[2]
                        ))
                    elif desc[0] == 'class':
                        calls.append(RawEdge(
                            from_fqn=from_fqn,
                            to_fqn=None,
                            edge_type='CALLS',
                            raw_expression=raw,
                            file=file_rel_path,
                            line=line,
                            kind='local_var',
                            scope_class=desc[1],
                            method_name=m_name,
                            current_class=current_class,
                            current_ns=current_ns,
                            file_aliases=aliases
                        ))
                    else:
                        calls.append(RawEdge(
                            from_fqn=from_fqn,
                            to_fqn=None,
                            edge_type='CALLS',
                            raw_expression=raw,
                            file=file_rel_path,
                            line=line,
                            kind='chain',
                            method_name=m_name,
                            current_class=current_class,
                            current_ns=current_ns,
                            file_aliases=aliases,
                            receiver=desc[1]
                        ))
                elif name_node is not None and name_node[0] == 'name' \
                        and VIEW_SCOPE in param_types:
                    # A view variable: typed by what the code rendering the view passes.
                    calls.append(RawEdge(
                        from_fqn=from_fqn,
                        to_fqn=None,
                        edge_type='CALLS',
                        raw_expression=raw,
                        file=file_rel_path,
                        line=line,
                        kind='chain',
                        method_name=get_text(name_node, code_bytes),
                        current_class=current_class,
                        current_ns=current_ns,
                        file_aliases=aliases,
                        receiver=('viewvar', var_text)
                    ))
                else:
                    calls.append(RawEdge(
                        from_fqn=from_fqn,
                        to_fqn=None,
                        edge_type='DYNAMIC_UNRESOLVED',
                        raw_expression=raw,
                        file=file_rel_path,
                        line=line,
                        kind='dynamic',
                        method_name=_member_name(name_node, code_bytes)
                    ))
            elif obj is not None and name_node is not None and name_node[0] == 'name' \
                    and (lookup := container_lookup(obj, code_bytes, current_class)) is not None:
                # `app(Foo::class)->m()`, `$this->app['events']->listen()`.
                calls.append(RawEdge(
                    from_fqn=from_fqn,
                    to_fqn=None,
                    edge_type='CALLS',
                    raw_expression=raw,
                    file=file_rel_path,
                    line=line,
                    kind='container',
                    scope_class=lookup[0],
                    method_name=get_text(name_node, code_bytes),
                    current_class=current_class,
                    current_ns=current_ns,
                    file_aliases=aliases,
                    via_method=lookup[1]
                ))
            elif current_class and name_node is not None and name_node[0] == 'name' \
                    and (prop := _this_prop_name(obj, code_bytes)) is not None:
                # `$this->prop->m()`: typed here if this class declares the
                # property, else pass 2 looks for it in the ancestors.
                calls.append(RawEdge(
                    from_fqn=from_fqn,
                    to_fqn=None,
                    edge_type='CALLS',
                    raw_expression=raw,
                    file=file_rel_path,
                    line=line,
                    kind='this_prop',
                    scope_class=prop_types.get(prop),
                    method_name=get_text(name_node, code_bytes),
                    current_class=current_class,
                    current_ns=current_ns,
                    file_aliases=aliases,
                    prop_name=prop
                ))
            elif obj is not None and name_node is not None and name_node[0] == 'name' \
                    and obj[0] in RECEIVER_EXPR_NODES \
                    and (desc := receiver_desc(obj, code_bytes, line_offsets, current_class,
                                               param_types, var_types, prop_types)) is not None:
                # `Post::where()->active()`, `(new Foo)->bar()`, `now()->addDay()`,
                # `$order->customer->notify()`: typed in pass 2 by return types.
                calls.append(RawEdge(
                    from_fqn=from_fqn,
                    to_fqn=None,
                    edge_type='CALLS',
                    raw_expression=raw,
                    file=file_rel_path,
                    line=line,
                    kind='chain',
                    method_name=get_text(name_node, code_bytes),
                    current_class=current_class,
                    current_ns=current_ns,
                    file_aliases=aliases,
                    receiver=desc
                ))
            else:
                calls.append(RawEdge(
                    from_fqn=from_fqn,
                    to_fqn=None,
                    edge_type='DYNAMIC_UNRESOLVED',
                    raw_expression=raw,
                    file=file_rel_path,
                    line=line,
                    kind='dynamic',
                    method_name=_member_name(name_node, code_bytes)
                ))

        elif ntype == 'scoped_call_expression':
            scope = n_children[0] if n_children else None
            name_node = None
            saw_colon = False
            for c in n_children:
                if c[0] == '::':
                    saw_colon = True
                elif saw_colon and c[0] != 'arguments':
                    name_node = c
                    break

            raw = get_text(n, code_bytes)
            line = get_line(n[1], line_offsets)

            if scope and name_node and name_node[0] == 'name':
                scope_text = get_text(scope, code_bytes)
                m_name = get_text(name_node, code_bytes)
                if m_name.lower() in CONTAINER_BIND_METHODS:
                    binding = container_binding_from_call(
                        n, m_name.lower(), from_fqn, current_class, current_ns, aliases,
                        file_rel_path, code_bytes, line)
                    if binding is not None:
                        calls.append(binding)
                if m_name.lower() in VIEW_REGISTRATION_METHODS:
                    reg = view_registration(n, scope_text, m_name, from_fqn, current_ns,
                                            aliases, file_rel_path, code_bytes, line)
                    if reg is not None:
                        calls.append(reg)
                elif m_name.lower() in ('make', 'first') \
                        and scope_text.lstrip('\\').lower() in VIEW_FACADES \
                        and (ve := php_view_edge(n, from_fqn, file_rel_path, code_bytes,
                                                 line)) is not None:
                    calls.append(ve)
                    if (vd := php_view_data(n, 1, tscope, line)) is not None:
                        calls.append(vd)
                    if (lv := livewire_view_row(ve, tscope)) is not None:
                        calls.append(lv)
                elif m_name.lower() in ('composer', 'creator', 'share') \
                        and scope_text.lstrip('\\').lower() in VIEW_FACADES:
                    calls.extend(view_composer_rows(n, m_name.lower(), tscope, line))
                elif m_name.lower() in ROUTE_NAME_METHODS \
                        and scope_text.lstrip('\\').lower() in ROUTE_NAME_FACADES \
                        and (re_ := route_name_edge(n, 'method', from_fqn, file_rel_path,
                                                    code_bytes, line)) is not None:
                    calls.append(re_)
                if scope_text in ('self', 'static'):
                    calls.append(RawEdge(
                        from_fqn=from_fqn,
                        to_fqn=None,
                        edge_type='CALLS',
                        raw_expression=raw,
                        file=file_rel_path,
                        line=line,
                        kind='self_static',
                        method_name=m_name,
                        current_class=current_class,
                        current_ns=current_ns,
                        file_aliases=aliases
                    ))
                elif scope_text == 'parent':
                    calls.append(RawEdge(
                        from_fqn=from_fqn,
                        to_fqn=None,
                        edge_type='CALLS',
                        raw_expression=raw,
                        file=file_rel_path,
                        line=line,
                        kind='parent',
                        method_name=m_name,
                        current_class=current_class,
                        current_ns=current_ns,
                        file_aliases=aliases
                    ))
                elif scope[0] in ('name', 'qualified_name', 'fully_qualified_name', 'relative_scope'):
                    calls.append(RawEdge(
                        from_fqn=from_fqn,
                        to_fqn=None,
                        edge_type='CALLS',
                        raw_expression=raw,
                        file=file_rel_path,
                        line=line,
                        kind='scoped_class',
                        scope_class=scope_text,
                        method_name=m_name,
                        current_class=current_class,
                        current_ns=current_ns,
                        file_aliases=aliases
                    ))
                else:
                    calls.append(RawEdge(
                        from_fqn=from_fqn,
                        to_fqn=None,
                        edge_type='DYNAMIC_UNRESOLVED',
                        raw_expression=raw,
                        file=file_rel_path,
                        line=line,
                        kind='dynamic',
                        method_name=m_name
                    ))
            else:
                calls.append(RawEdge(
                    from_fqn=from_fqn,
                    to_fqn=None,
                    edge_type='DYNAMIC_UNRESOLVED',
                    raw_expression=raw,
                    file=file_rel_path,
                    line=line,
                    kind='dynamic'
                ))

        elif ntype == 'object_creation_expression':
            raw = get_text(n, code_bytes)
            line = get_line(n[1], line_offsets)
            cls_node = None
            for child in n_children:
                if child[0] in ('name', 'qualified_name', 'fully_qualified_name'):
                    cls_node = child
                    break
            if cls_node:
                cls_text = get_text(cls_node, code_bytes)
                calls.append(RawEdge(
                    from_fqn=from_fqn,
                    to_fqn=None,
                    edge_type='CALLS',
                    raw_expression=raw,
                    file=file_rel_path,
                    line=line,
                    kind='new',
                    scope_class=cls_text,
                    current_class=current_class,
                    current_ns=current_ns,
                    file_aliases=aliases
                ))
            else:
                calls.append(RawEdge(
                    from_fqn=from_fqn,
                    to_fqn=None,
                    edge_type='DYNAMIC_UNRESOLVED',
                    raw_expression=raw,
                    file=file_rel_path,
                    line=line,
                    kind='dynamic'
                ))

        elif ntype in INCLUDE_NODE_TYPES:
            raw = get_text(n, code_bytes)
            line = get_line(n[1], line_offsets)
            # Pick the first literal string anywhere in the expression, so the
            # very common `require_once __DIR__ . '/boot.php'` still yields a path.
            target = None
            probe = list(n_children)
            while probe:
                child = probe.pop(0)
                if child[0] == 'encapsed_string':
                    inner = get_child_by_type(child, 'string_content')
                    target = get_text(inner, code_bytes) if inner else None
                    break
                if child[0] == 'string':
                    inner = get_child_by_type(child, 'string_content')
                    target = (get_text(inner, code_bytes) if inner
                              else get_text(child, code_bytes).strip('\'"'))
                    break
                probe.extend(child[3])
            if target:
                target = target.lstrip('/')
            calls.append(RawEdge(
                from_fqn=from_fqn,
                to_fqn=None,
                edge_type='INCLUDES',
                raw_expression=raw,
                file=file_rel_path,
                line=line,
                kind='include',
                scope_class=target
            ))

        elif ntype == 'function_call_expression':
            fn_node = n_children[0] if n_children else None
            raw = get_text(n, code_bytes)
            line = get_line(n[1], line_offsets)
            if fn_node and fn_node[0] in ('name', 'qualified_name', 'fully_qualified_name'):
                fn_name = get_text(fn_node, code_bytes)
                if fn_name.startswith(BLADE_MARKER):
                    calls.extend(blade_marker_edges(n, fn_name[len(BLADE_MARKER):], from_fqn,
                                                    file_rel_path, code_bytes, line))
                    if (vd := blade_marker_data(n, fn_name[len(BLADE_MARKER):], tscope,
                                                line)) is not None:
                        calls.append(vd)
                elif fn_name in ('call_user_func', 'call_user_func_array', 'forward_static_call', 'forward_static_call_array'):
                    calls.append(RawEdge(
                        from_fqn=from_fqn,
                        to_fqn=None,
                        edge_type='DYNAMIC_UNRESOLVED',
                        raw_expression=raw,
                        file=file_rel_path,
                        line=line,
                        kind='dynamic'
                    ))
                else:
                    calls.append(RawEdge(
                        from_fqn=from_fqn,
                        to_fqn=None,
                        edge_type='CALLS',
                        raw_expression=raw,
                        file=file_rel_path,
                        line=line,
                        kind='function',
                        method_name=fn_name,
                        current_ns=current_ns,
                        file_aliases=aliases
                    ))
                    if fn_name.lstrip('\\').lower() == 'view' \
                            and (ve := php_view_edge(n, from_fqn, file_rel_path, code_bytes,
                                                     line)) is not None:
                        calls.append(ve)
                        if (vd := php_view_data(n, 1, tscope, line)) is not None:
                            calls.append(vd)
                        if (lv := livewire_view_row(ve, tscope)) is not None:
                            calls.append(lv)
                    elif fn_name.lstrip('\\').lower() in ROUTE_NAME_FUNCTIONS \
                            and (re_ := route_name_edge(
                                n, fn_name.lstrip('\\').lower(), from_fqn, file_rel_path,
                                code_bytes, line)) is not None:
                        calls.append(re_)
            else:
                calls.append(RawEdge(
                    from_fqn=from_fqn,
                    to_fqn=None,
                    edge_type='DYNAMIC_UNRESOLVED',
                    raw_expression=raw,
                    file=file_rel_path,
                    line=line,
                    kind='dynamic'
                ))

        elif ntype in ('member_access_expression', 'nullsafe_member_access_expression'):
            # `$user->posts`: pass 2 keeps it as a call to `posts()` when it is an
            # Eloquent relation read through __get, or to an accessor --
            # `$user->full_name = ...` to a mutator -- and drops it otherwise.
            if len(n_children) >= 3 and n_children[2][0] == 'name':
                obj = n_children[0]
                name = get_text(n_children[2], code_bytes)
                own = obj[0] == 'variable_name' and get_text(obj, code_bytes) == '$this'
                if not (own and '$' + name in prop_types) \
                        and (desc := receiver_desc(obj, code_bytes, line_offsets, current_class,
                                                   param_types, var_types, prop_types)) is not None:
                    calls.append(RawEdge(
                        from_fqn=from_fqn,
                        to_fqn=None,
                        edge_type='CALLS',
                        raw_expression=get_text(n, code_bytes),
                        file=file_rel_path,
                        line=get_line(n[1], line_offsets),
                        kind='relation_prop',
                        method_name=name,
                        current_class=current_class,
                        current_ns=current_ns,
                        file_aliases=aliases,
                        via_method='set' if id(n) in written else None,
                        receiver=desc
                    ))

        elif ntype == 'assignment_expression' and n_children:
            written.add(id(n_children[0]))   # `$model->attr = ...` sets, not reads

        for c in reversed(n_children):
            stack.append(c)

    return calls


# Declarations PHP allows inside a conditional at file scope. The idiom is
# `if (!function_exists('env')) { function env() {...} }` -- every Laravel helper
# and most legacy helper files are written that way -- and also
# `if (!class_exists('X')) { class X {} }`.
DECLARATION_NODE_TYPES = (
    'class_declaration', 'interface_declaration', 'trait_declaration',
    'enum_declaration', 'function_definition',
)
GUARD_CONTAINER_TYPES = ('if_statement', 'else_clause', 'else_if_clause',
                         'compound_statement', 'colon_block')


def _hoist_guarded_declarations(node: ASTNode, depth: int = 0) -> Tuple[
        ASTNode, List[Tuple[ASTNode, ASTNode, int]]]:
    """
    Splits a file-scope conditional into (the conditional without its
    declarations, [(declaration, its parent, index in parent)]).

    The stripped copy keeps the condition and any other statements so they are
    still attributed to the file; the declarations are processed like
    top-level ones. Before this, they were not indexed at all and the calls in
    their bodies were credited to `file:<path>`.
    """
    found: List[Tuple[ASTNode, ASTNode, int]] = []
    if depth > 6:
        return node, found
    kept: List[ASTNode] = []
    for idx, child in enumerate(node[3]):
        if child[0] in DECLARATION_NODE_TYPES:
            found.append((child, node, idx))
        elif child[0] in GUARD_CONTAINER_TYPES:
            stripped, inner = _hoist_guarded_declarations(child, depth + 1)
            found.extend(inner)
            kept.append(stripped)
        else:
            kept.append(child)
    if not found:
        return node, found
    return (node[0], node[1], node[2], kept), found


def _append_top_node(top_nodes: List[Tuple[str, ASTNode, ASTNode, int]], ns: str,
                     node: ASTNode, parent: ASTNode, idx: int) -> None:
    if node[0] == 'if_statement':
        stripped, decls = _hoist_guarded_declarations(node)
        if decls:
            top_nodes.append((ns, stripped, parent, idx))
            for decl, decl_parent, decl_idx in decls:
                top_nodes.append((ns, decl, decl_parent, decl_idx))
            return
    top_nodes.append((ns, node, parent, idx))


def _promoted_properties(ctor: ASTNode, class_fqn: str, class_props: Dict[str, str],
                         ns: str, aliases: Dict[str, str], file_rel_path: str,
                         code_bytes: bytes, line_offsets: List[int],
                         file_hash: str, indexed_at: str) -> List[Symbol]:
    """Property symbols for constructor promotion (`__construct(private Foo $x)`)."""
    out: List[Symbol] = []
    params = get_child_by_type(ctor, 'formal_parameters')
    for p in (params[3] if params else ()):
        if p[0] != 'property_promotion_parameter':
            continue
        pvar = get_child_by_type(p, 'variable_name')
        if not pvar:
            continue
        pname = get_text(pvar, code_bytes)
        vis = get_child_by_type(p, 'visibility_modifier')
        p_type = class_props.get(pname)
        out.append(Symbol(
            id=None,
            fqn=f"{class_fqn}::{pname}",
            type='property',
            file=file_rel_path,
            line_start=get_line(p[1], line_offsets),
            line_end=get_line(p[2], line_offsets),
            signature=' '.join(get_text(p, code_bytes).split()),
            docblock=None,
            visibility=get_text(vis, code_bytes).lower() if vis else 'public',
            is_static=0,
            is_abstract=0,
            parent_class=class_fqn,
            file_hash=file_hash,
            indexed_at=indexed_at,
            return_type=qualify_typed(p_type, ns, aliases) if p_type else None
        ))
    return out


def parse_file_pass1(
    file_rel_path: str,
    code_bytes: bytes,
    file_hash: str,
    root: ASTNode,
    indexed_at: str
) -> Tuple[List[Symbol], List[RawEdge]]:
    """Pass 1: Extract all symbols and raw call sites from pure AST."""
    symbols: List[Symbol] = []
    raw_edges: List[RawEdge] = []
    line_offsets = build_line_offsets(code_bytes)

    current_ns = ''
    top_nodes: List[Tuple[str, ASTNode, ASTNode, int]] = []

    for i, child in enumerate(root[3]):
        if child[0] == 'php_tag':
            continue
        if child[0] == 'namespace_definition':
            body = get_child_by_type(child, 'compound_statement')
            name_node = get_child_by_type(child, 'namespace_name')
            ns_name = get_text(name_node, code_bytes).lstrip('\\') if name_node else ''
            if body:
                for j, bchild in enumerate(body[3]):
                    _append_top_node(top_nodes, ns_name, bchild, body, j)
            else:
                current_ns = ns_name
        else:
            _append_top_node(top_nodes, current_ns, child, root, i)

    # Extract use declarations per namespace
    ns_use_nodes: Dict[str, List[ASTNode]] = {}
    for ns, node, _, _ in top_nodes:
        if node[0] == 'namespace_use_declaration':
            ns_use_nodes.setdefault(ns, []).append(node)

    ns_aliases: Dict[str, Dict[str, str]] = {}
    for ns, u_nodes in ns_use_nodes.items():
        ns_aliases[ns] = extract_uses_from_block(u_nodes, code_bytes)

    # Statements sitting directly at file scope. Without this, procedural code
    # (entry points, bootstrap scripts, templates) contributes no edges at all:
    # ~4,500 of 19,963 files of one legacy app produced zero edges before this was added.
    # They are attributed to a synthetic `file:<relpath>` symbol.
    file_fqn = f"file:{file_rel_path}"
    # A Blade view always gets its file symbol: it is what `@include` and `view()` reach.
    # Its comments stay in: `@php /** @var Post $post */ @endphp` is how a view types.
    view_file = is_blade(file_rel_path)
    toplevel_nodes = [
        node for _, node, _, _ in top_nodes
        if node[0] not in (
            'class_declaration', 'interface_declaration', 'trait_declaration',
            'enum_declaration', 'function_definition', 'namespace_use_declaration',
            'namespace_definition', 'php_tag', 'text_interpolation',
        ) and (view_file or node[0] != 'comment')
    ]
    if toplevel_nodes or view_file:
        tl_ns = top_nodes[0][0] if top_nodes else ''
        tl_aliases = ns_aliases.get(tl_ns, {})
        tl_params = dict(BLADE_VIEW_VARS, **{VIEW_SCOPE: ''}) if view_file else {}
        synthetic_body: ASTNode = ('program', root[1], root[2], toplevel_nodes)
        tl_vars = collect_local_var_types(synthetic_body, code_bytes, line_offsets, None,
                                          param_types=tl_params)
        tl_calls = extract_calls_from_body(
            synthetic_body,
            file_fqn,
            None,
            tl_ns,
            tl_aliases,
            file_rel_path,
            code_bytes,
            line_offsets,
            tl_params,
            tl_vars
        )
        if tl_calls:
            raw_edges.extend(tl_calls)
        if view_file or any(c.kind != 'binding' for c in tl_calls):
            symbols.append(Symbol(
                id=None,
                fqn=file_fqn,
                type='file',
                file=file_rel_path,
                line_start=1,
                line_end=max(1, len(line_offsets)),
                signature=f"file {file_rel_path}",
                docblock=None,
                visibility=None,
                is_static=0,
                is_abstract=0,
                parent_class=None,
                file_hash=file_hash,
                indexed_at=indexed_at
            ))

    for ns, node, parent_node, child_idx in top_nodes:
        aliases = ns_aliases.get(ns, {})
        ntype = node[0]

        if ntype in ('class_declaration', 'interface_declaration', 'trait_declaration', 'enum_declaration'):
            name_node = get_child_by_type(node, 'name')
            if not name_node:
                continue
            class_name = get_text(name_node, code_bytes)
            class_fqn = f"{ns}\\{class_name}" if ns else class_name

            if ntype == 'class_declaration':
                sym_type = 'class'
            elif ntype == 'interface_declaration':
                sym_type = 'interface'
            elif ntype == 'trait_declaration':
                sym_type = 'trait'
            else:
                sym_type = 'enum'

            visibility, is_static, is_abstract = extract_modifiers(node, code_bytes)
            docblock = extract_docblock(parent_node, child_idx, code_bytes, line_offsets)
            signature = extract_signature(node, code_bytes)
            line_start = get_line(node[1], line_offsets)
            line_end = get_line(node[2], line_offsets)

            class_symbol_idx = len(symbols)
            symbols.append(Symbol(
                id=None,
                fqn=class_fqn,
                type=sym_type,
                file=file_rel_path,
                line_start=line_start,
                line_end=line_end,
                signature=signature,
                docblock=docblock,
                visibility=None,
                is_static=0,
                is_abstract=is_abstract,
                parent_class=None,
                file_hash=file_hash,
                indexed_at=indexed_at
            ))

            # Extends (base_clause)
            base_clause = get_child_by_type(node, 'base_clause')
            if base_clause:
                for child in base_clause[3]:
                    if child[0] in ('name', 'qualified_name', 'fully_qualified_name'):
                        parent_raw = get_text(child, code_bytes)
                        raw_edges.append(RawEdge(
                            from_fqn=class_fqn,
                            to_fqn=None,
                            edge_type='EXTENDS',
                            raw_expression=f"extends {parent_raw}",
                            file=file_rel_path,
                            line=get_line(child[1], line_offsets),
                            kind='extends',
                            scope_class=parent_raw,
                            current_ns=ns,
                            file_aliases=aliases
                        ))

            # Implements (class_interface_clause)
            iface_clause = get_child_by_type(node, 'class_interface_clause') or get_child_by_type(node, 'interfaces')
            if iface_clause:
                for child in iface_clause[3]:
                    if child[0] in ('name', 'qualified_name', 'fully_qualified_name'):
                        iface_raw = get_text(child, code_bytes)
                        raw_edges.append(RawEdge(
                            from_fqn=class_fqn,
                            to_fqn=None,
                            edge_type='IMPLEMENTS',
                            raw_expression=f"implements {iface_raw}",
                            file=file_rel_path,
                            line=get_line(child[1], line_offsets),
                            kind='implements',
                            scope_class=iface_raw,
                            current_ns=ns,
                            file_aliases=aliases
                        ))

            # Body members. Enums carry 'enum_declaration_list'; using only
            # 'declaration_list' silently skipped every enum method and case.
            body = (get_child_by_type(node, 'declaration_list')
                    or get_child_by_type(node, 'enum_declaration_list'))
            facade_accessor: Optional[ASTNode] = None
            if body:
                class_props = collect_class_prop_types(body, code_bytes, line_offsets,
                                                       doc_templates(docblock))
                for j, member in enumerate(body[3]):
                    mtype = member[0]

                    if mtype == 'use_declaration':
                        for tchild in member[3]:
                            if tchild[0] in ('name', 'qualified_name', 'fully_qualified_name'):
                                trait_raw = get_text(tchild, code_bytes)
                                raw_edges.append(RawEdge(
                                    from_fqn=class_fqn,
                                    to_fqn=None,
                                    edge_type='USES_TRAIT',
                                    raw_expression=f"use {trait_raw}",
                                    file=file_rel_path,
                                    line=get_line(tchild[1], line_offsets),
                                    kind='uses_trait',
                                    scope_class=trait_raw,
                                    current_ns=ns,
                                    file_aliases=aliases
                                ))

                    elif mtype == 'property_declaration':
                        p_vis, p_static, _ = extract_modifiers(member, code_bytes)
                        p_doc = extract_docblock(body, j, code_bytes, line_offsets)
                        for pel in get_children_by_type(member, 'property_element'):
                            pvar = get_child_by_type(pel, 'variable_name')
                            if not pvar:
                                continue
                            pname = get_text(pvar, code_bytes)
                            p_type = class_props.get(pname)
                            symbols.append(Symbol(
                                id=None,
                                fqn=f"{class_fqn}::{pname}",
                                type='property',
                                file=file_rel_path,
                                line_start=get_line(member[1], line_offsets),
                                line_end=get_line(member[2], line_offsets),
                                signature=extract_signature(member, code_bytes),
                                docblock=p_doc,
                                visibility=p_vis or 'public',
                                is_static=p_static,
                                is_abstract=0,
                                parent_class=class_fqn,
                                file_hash=file_hash,
                                indexed_at=indexed_at,
                                # Qualified: subclasses in other files read it.
                                return_type=qualify_typed(p_type, ns, aliases) if p_type else None
                            ))

                    elif mtype == 'const_declaration':
                        c_vis, _, _ = extract_modifiers(member, code_bytes)
                        c_doc = extract_docblock(body, j, code_bytes, line_offsets)
                        for cel in get_children_by_type(member, 'const_element'):
                            cname_node = get_child_by_type(cel, 'name')
                            if not cname_node:
                                continue
                            symbols.append(Symbol(
                                id=None,
                                fqn=f"{class_fqn}::{get_text(cname_node, code_bytes)}",
                                type='constant',
                                file=file_rel_path,
                                line_start=get_line(member[1], line_offsets),
                                line_end=get_line(member[2], line_offsets),
                                signature=extract_signature(member, code_bytes),
                                docblock=c_doc,
                                visibility=c_vis or 'public',
                                is_static=1,
                                is_abstract=0,
                                parent_class=class_fqn,
                                file_hash=file_hash,
                                indexed_at=indexed_at
                            ))

                    elif mtype == 'enum_case':
                        ec_name = get_child_by_type(member, 'name')
                        if ec_name:
                            symbols.append(Symbol(
                                id=None,
                                fqn=f"{class_fqn}::{get_text(ec_name, code_bytes)}",
                                type='enum_case',
                                file=file_rel_path,
                                line_start=get_line(member[1], line_offsets),
                                line_end=get_line(member[2], line_offsets),
                                signature=extract_signature(member, code_bytes),
                                docblock=extract_docblock(body, j, code_bytes, line_offsets),
                                visibility='public',
                                is_static=1,
                                is_abstract=0,
                                parent_class=class_fqn,
                                file_hash=file_hash,
                                indexed_at=indexed_at
                            ))

                    elif mtype == 'method_declaration':
                        m_name_node = get_child_by_type(member, 'name')
                        if not m_name_node:
                            continue
                        method_name = get_text(m_name_node, code_bytes)
                        method_fqn = f"{class_fqn}::{method_name}"
                        if method_name.lower() == 'getfacadeaccessor':
                            facade_accessor = member
                        m_vis, m_static, m_abs = extract_modifiers(member, code_bytes)
                        if m_vis is None:
                            m_vis = 'public'
                        if sym_type == 'interface':
                            m_abs = 1
                        m_doc = extract_docblock(body, j, code_bytes, line_offsets)
                        m_sig = extract_signature(member, code_bytes)
                        m_lstart = get_line(member[1], line_offsets)
                        m_lend = get_line(member[2], line_offsets)

                        symbols.append(Symbol(
                            id=None,
                            fqn=method_fqn,
                            type='method',
                            file=file_rel_path,
                            line_start=m_lstart,
                            line_end=m_lend,
                            signature=m_sig,
                            docblock=m_doc,
                            visibility=m_vis,
                            is_static=m_static,
                            is_abstract=m_abs,
                            parent_class=class_fqn,
                            file_hash=file_hash,
                            indexed_at=indexed_at,
                            return_type=(conditional_return(member, m_doc, code_bytes, ns,
                                                            aliases)
                                         or method_return_type(member, m_doc, code_bytes, ns,
                                                               aliases, docblock))
                        ))

                        if method_name.lower() == '__construct':
                            symbols.extend(_promoted_properties(
                                member, class_fqn, class_props, ns, aliases,
                                file_rel_path, code_bytes, line_offsets, file_hash, indexed_at))

                        m_body = get_child_by_type(member, 'compound_statement')
                        if m_body:
                            m_params, m_seed = doc_param_types(
                                member, m_doc, code_bytes, m_lstart,
                                extract_param_types(member, code_bytes),
                                doc_templates(docblock, m_doc))
                            scope_seed = (_scope_query_seed(member, class_fqn, m_lstart,
                                                            m_params, code_bytes)
                                          if len(method_name) > 5
                                          and method_name.lower().startswith('scope') else None)
                            m_seed.update(scope_seed or {})
                            m_vars = collect_local_var_types(
                                m_body, code_bytes, line_offsets, class_fqn, class_props,
                                m_params, m_seed)
                            m_calls = extract_calls_from_body(
                                m_body,
                                method_fqn,
                                class_fqn,
                                ns,
                                aliases,
                                file_rel_path,
                                code_bytes,
                                line_offsets,
                                m_params,
                                m_vars,
                                class_props
                            )
                            raw_edges.extend(m_calls)
                            if method_name.lower() == 'gettemplate' and sym_type == 'class':
                                raw_edges.append(form_template_row(
                                    member, m_body, class_fqn, method_fqn, file_rel_path,
                                    code_bytes, m_lstart))
                            elif method_name.lower() == 'handlerequest':
                                em = event_method_row(member, m_body, class_fqn, method_fqn,
                                                      file_rel_path, code_bytes, m_lstart)
                                if em is not None:
                                    raw_edges.append(em)
                            m_sym = next(x for x in reversed(symbols) if x.fqn == method_fqn)
                            if m_sym.return_type is None:
                                m_sym.return_type = inferred_return(
                                    m_body, code_bytes, line_offsets, class_fqn, m_params,
                                    m_vars, class_props, ns, aliases)

            # On a class symbol, return_type holds the classes undeclared calls
            # are forwarded to (class_forward_targets): facades and @mixin.
            symbols[class_symbol_idx].return_type = class_forward_targets(
                docblock, facade_accessor, code_bytes, ns, aliases)
            if docblock and '@method' in docblock:
                doc_at = code_bytes.rfind(docblock.encode('utf-8'), 0, node[1])
                raw_edges.extend(doc_method_edges(
                    class_fqn, docblock,
                    get_line(doc_at, line_offsets) if doc_at >= 0 else line_start,
                    ns, aliases, file_rel_path))
            if body and sym_type == 'class':
                raw_edges.extend(model_cast_edges(
                    class_fqn, body, code_bytes, line_offsets, ns, aliases, file_rel_path))
                raw_edges.extend(class_registration_edges(
                    class_fqn, body, code_bytes, line_offsets, ns, aliases, file_rel_path))

        elif ntype == 'function_definition':
            fn_name_node = get_child_by_type(node, 'name')
            if not fn_name_node:
                continue
            fn_name = get_text(fn_name_node, code_bytes)
            fn_fqn = f"{ns}\\{fn_name}" if ns else f"global\\{fn_name}"

            fn_doc = extract_docblock(parent_node, child_idx, code_bytes, line_offsets)
            fn_sig = extract_signature(node, code_bytes)
            fn_lstart = get_line(node[1], line_offsets)
            fn_lend = get_line(node[2], line_offsets)

            laravel_helper = fn_name.lower() if not ns and file_rel_path.replace(
                '\\', '/').endswith(LARAVEL_HELPERS_FILE) else None
            symbols.append(Symbol(
                id=None,
                fqn=fn_fqn,
                type='function',
                file=file_rel_path,
                line_start=fn_lstart,
                line_end=fn_lend,
                signature=fn_sig,
                docblock=fn_doc,
                visibility=None,
                is_static=0,
                is_abstract=0,
                parent_class=None,
                file_hash=file_hash,
                indexed_at=indexed_at,
                return_type=(conditional_return(node, fn_doc, code_bytes, ns, aliases,
                                                laravel_helper)
                             or method_return_type(node, fn_doc, code_bytes, ns, aliases))
            ))

            fn_body = get_child_by_type(node, 'compound_statement')
            if fn_body:
                fn_params, fn_seed = doc_param_types(
                    node, fn_doc, code_bytes, fn_lstart, extract_param_types(node, code_bytes),
                    doc_templates(fn_doc))
                fn_vars = collect_local_var_types(
                    fn_body, code_bytes, line_offsets, None, None, fn_params, fn_seed)
                fn_calls = extract_calls_from_body(
                    fn_body,
                    fn_fqn,
                    None,
                    ns,
                    aliases,
                    file_rel_path,
                    code_bytes,
                    line_offsets,
                    fn_params,
                    fn_vars
                )
                raw_edges.extend(fn_calls)
                fn_sym = next(x for x in reversed(symbols) if x.fqn == fn_fqn)
                if fn_sym.return_type is None:
                    fn_sym.return_type = inferred_return(
                        fn_body, code_bytes, line_offsets, None, fn_params, fn_vars, {},
                        ns, aliases)

    return symbols, raw_edges


class HierarchyResolver:
    """Pass 2: Resolves all raw call sites and relationships against the global symbol table."""

    def __init__(self, all_symbols: List[Symbol],
                 bindings: Iterable[Tuple[str, str, str, str]] = ()):
        self.symbol_fqns: Set[str] = {s.fqn for s in all_symbols}
        self.class_fqns: Set[str] = {
            s.fqn for s in all_symbols if s.type in ('class', 'interface', 'trait', 'enum')
        }
        self.interface_fqns: Set[str] = {s.fqn for s in all_symbols if s.type == 'interface'}
        self.trait_fqns: Set[str] = {s.fqn for s in all_symbols if s.type == 'trait'}
        # Trait -> classes that have it in their hierarchy (see trait_users), built
        # on first use once every relationship is known.
        self._trait_users: Optional[Dict[str, List[str]]] = None
        # Lower-cased namespaces of indexed classes (see _dangling_class), built lazily.
        self._namespaces: Optional[Set[str]] = None
        self.parents: Dict[str, List[str]] = {}
        self.traits: Dict[str, List[str]] = {}
        # Implemented interfaces: consulted only after the method missed everywhere
        # else (see _interface_call), never in resolve_method_in_hierarchy.
        self.interfaces: Dict[str, List[str]] = {}
        # Declared return types, used to type a receiver assigned from a call
        # (`$repo = $this->getRepository(); $repo->find(1);`).
        self.return_types: Dict[str, str] = {
            s.fqn: s.return_type for s in all_symbols
            if s.return_type and s.type in ('method', 'function')
            and not s.return_type.startswith('{')
        }
        # Return types inferred from `return` statements (inferred_return), typed
        # on first use; _inferred_types memoizes them, None while in progress.
        self.inferred_returns: Dict[str, str] = {
            s.fqn: s.return_type for s in all_symbols
            if s.return_type and s.type in ('method', 'function')
            and s.return_type.startswith('{')
        }
        self._inferred_types: Dict[str, Optional[Tuple[str, Optional[str]]]] = {}
        self._inferring: Set[str] = set()
        self._inferring_cycle = False
        # Property types, qualified in pass 1 (`Class::$prop` -> `\\Ns\\Type`),
        # for `$this->prop->m()` where an ancestor declares the property.
        self.prop_types: Dict[str, str] = {
            s.fqn: s.return_type for s in all_symbols
            if s.return_type and s.type == 'property'
        }
        # Facades and @mixin: class -> qualified classes undeclared calls go to.
        self.forwards: Dict[str, List[str]] = {
            s.fqn: s.return_type.split('|') for s in all_symbols
            if s.return_type and s.type in ('class', 'interface', 'trait', 'enum')
        }
        # PHP class, method and function names are case-insensitive, and legacy
        # code relies on it (`documentmanager::get()`). Exact lookups stay first;
        # these maps are consulted only on a miss, and only map a spelling that is
        # unambiguous -- two FQNs differing only in case map to nothing.
        self.class_lower = self._lower_map(self.class_fqns)
        self.symbol_lower = self._lower_map(
            s.fqn for s in all_symbols if s.type in ('method', 'function'))
        self._alias_lower: Dict[int, Dict[str, str]] = {}
        # Laravel container (rows of the `bindings` table): string key -> class,
        # abstract class/contract (lower-cased) -> class, global alias
        # (lower-cased) -> class.
        # Guard name ('' for the default guard) -> user model, from config/auth.php.
        bindings = list(bindings)
        # JS/TS modules are resolved by JSResolver, built on the first js_* edge.
        self._js_source = (all_symbols, bindings)
        self._js: Optional[JSResolver] = None
        self.bound_keys, self.bound_classes, self.class_aliases, self.auth_models = \
            self._binding_maps(r for r in bindings if r[2] not in ('method', 'cast', 'view_data', 'view_composer'))
        # `@method` tags (kind 'method' rows): class -> lower-cased name ->
        # (`Class::name` as written, what it returns -- see doc_method_edges).
        self.magic: Dict[str, Dict[str, Tuple[str, str]]] = {}
        for abstract, concrete, kind, _file in bindings:
            if kind == 'method':
                cls, _, name = abstract.partition('::')
                self.magic.setdefault(cls, {}).setdefault(name.lower(), (abstract, concrete))
        # Eloquent attribute casts (kind 'cast' rows, see model_cast_edges):
        # class -> attribute -> concrete.
        self.casts: Dict[str, Dict[str, str]] = {}
        for abstract, concrete, kind, _file in bindings:
            if kind == 'cast':
                cls, _, attr = abstract.partition('::')
                self.casts.setdefault(cls, {})[attr] = concrete
        # Where views and components live (see view_registration): view namespace ->
        # directories, anonymous component prefix ('' for none) -> directories,
        # component prefix -> PHP namespace, component tag -> class.
        self.view_namespaces: Dict[str, List[str]] = {}
        self.blade_anon: Dict[str, List[str]] = {}
        self.blade_ns: Dict[str, str] = {}
        self.blade_alias: Dict[str, str] = {}
        for abstract, concrete, kind, _file in bindings:
            if kind in ('view_ns', 'blade_anon'):
                dirs = (self.view_namespaces if kind == 'view_ns' else self.blade_anon) \
                    .setdefault(abstract, [])
                if concrete not in dirs:
                    dirs.append(concrete)
            elif kind == 'blade_ns':
                self.blade_ns.setdefault(abstract, concrete)
            elif kind == 'blade_alias':
                self.blade_alias.setdefault(abstract, concrete)
        # What views are rendered with (kind 'view_data' rows, see view_data_row),
        # read into sites on the first view variable pass 2 meets.
        self._view_data_rows = [(a, c, f) for a, c, kind, f in bindings if kind == 'view_data']
        self._view_composers = [(a, c, f) for a, c, kind, f in bindings
                                if kind == 'view_composer']
        self._view_sites: Optional[Dict[str, List[Tuple[Optional[Dict[str, Optional[Tuple]]],
                                                        bool, str, RawEdge]]]] = None
        self._view_var_cache: Dict[Tuple[str, str], Any] = {}
        self._view_var_stack: Set[Tuple[str, str]] = set()
        # Livewire: `render()` views per class (kind 'livewire_view'), the
        # file and public properties of each class, view -> components, built lazily.
        self._livewire_rows = [(a, c, f) for a, c, kind, f in bindings
                               if kind == 'livewire_view']
        # class -> what its getTemplate() loads; template -> the templates pasting it.
        self._form_template_rows: Dict[str, Dict[str, Any]] = {}
        self._tpl_includers: Dict[str, Set[str]] = {}
        self._event_methods: Dict[str, str] = {}
        for abstract, concrete, kind, _file in bindings:
            if kind == 'form_template':
                try:
                    self._form_template_rows[abstract] = json.loads(concrete)
                except ValueError:
                    pass
            elif kind == 'tpl_include':
                self._tpl_includers.setdefault(abstract, set()).add(concrete)
            elif kind == 'event_method':
                self._event_methods[abstract] = concrete
        self._template_forms: Optional[Dict[str, Set[str]]] = None
        # `$this->prop` template names: `Class::$prop` -> its literal default.
        wanted = {n[len(TEMPLATE_PROP):] for row in self._form_template_rows.values()
                  for n in row.get('names', ()) if n.startswith(TEMPLATE_PROP)}
        self._template_props: Dict[str, str] = {}
        for s in all_symbols:
            if s.type == 'property' and s.signature and \
                    s.fqn.rpartition('::$')[2] in wanted and \
                    (m := TEMPLATE_PROP_DEFAULT_RE.search(s.signature)) is not None:
                self._template_props[s.fqn] = m.group(2)
        self._form_handlers: Dict[str, List[str]] = {}
        # Events and policies: event (lower-cased) -> `Listener::method`s,
        # registered and discovered apart; (model, policy) pairs; ability -> callable.
        self.listeners: Dict[str, List[str]] = {}
        self.found_listeners: Dict[str, List[str]] = {}
        self.policy_rows: List[Tuple[str, str]] = []
        self.gate_abilities: Dict[str, str] = {}
        for abstract, concrete, kind, _file in bindings:
            if kind in ('listen', 'listen_found'):
                (self.listeners if kind == 'listen' else self.found_listeners) \
                    .setdefault(abstract.lower(), []).append(concrete)
            elif kind == 'policy':
                self.policy_rows.append((abstract, concrete))
            elif kind == 'gate':
                self.gate_abilities.setdefault(abstract, concrete)
        self.class_files: Dict[str, str] = {
            s.fqn: s.file for s in all_symbols if s.type in ('class', 'trait')}
        self.public_props: Dict[str, List[str]] = {}
        for s in all_symbols:
            if s.type == 'property' and s.visibility in ('public', None) and not s.is_static:
                cls, _, prop = s.fqn.partition('::')
                self.public_props.setdefault(cls, []).append(prop)
        self._livewire_views: Optional[Dict[str, List[str]]] = None
        self._livewire_cache: Dict[str, Optional[str]] = {}
        self._livewire_stack: Set[str] = set()
        self.enum_fqns: Set[str] = {s.fqn for s in all_symbols if s.type == 'enum'}
        self.magic_fqns: Set[str] = {
            fqn for names in self.magic.values() for fqn, _ in names.values()}
        self._eloquent_kinds: Dict[str, Optional[str]] = {}
        self._containers: Dict[str, bool] = {}
        # `$this->app->make(X)` style lookups are trusted only when Laravel's
        # container is indexed; the `app()`/`resolve()` helpers unless the project
        # declares a global function of that name outside Laravel's helpers.php.
        self.laravel = LARAVEL_CONTAINER_CLASS in self.class_fqns
        self.custom_helpers: Set[str] = {
            s.fqn for s in all_symbols
            if s.type == 'function'
            and s.fqn in ('global\\app', 'global\\resolve', 'global\\route', 'global\\to_route')
            and not s.file.replace('\\', '/').endswith(LARAVEL_HELPERS_FILE)
        }
        # Route name -> its `route:` symbol. Laravel's name lookup keeps the route
        # registered last; one route with several verbs (PUT/PATCH) is its first symbol.
        self.route_names: Dict[str, str] = {}
        for s in all_symbols:
            if s.type == 'route' and s.signature \
                    and (m := ROUTE_SIGNATURE_NAME.match(s.signature)) is not None:
                prev = self.route_names.get(m.group(3))
                if prev is None or prev.partition(' ')[2] != m.group(2):
                    self.route_names[m.group(3)] = s.fqn
        # (verb, path segments, fqn) of every backend route; Nuxt pages are not called.
        self.http_routes: List[Tuple[str, List[str], str]] = []
        for s in all_symbols:
            if s.type == 'route':
                verb, _, path = s.fqn[len('route:'):].partition(' ')
                if verb != 'PAGE':
                    self.http_routes.append((verb, [p for p in path.split('/') if p], s.fqn))

    def http_edge(self, raw: RawEdge) -> Optional[Edge]:
        """the route an HTTP call reaches, None when no route or several fit. The route
        may have more leading literal segments than the URL (`/posts` -> `/api/posts`, the
        client's base URL); an exact fit beats a catch-all, then fewer extra segments win,
        then an `api` prefix. A catch-all route never takes a URL with a prefix added."""
        url = [p for p in (raw.scope_class or '').split('/') if p]
        best: Optional[Tuple[int, int, int]] = None
        found: Set[str] = set()
        for verb, segs, fqn in self.http_routes:
            if raw.method_name is not None and verb not in (raw.method_name, 'ANY'):
                continue
            for skip in range(len(segs) + 1):
                if skip and segs[skip - 1].startswith('{'):
                    break
                loose = _http_match(segs[skip:], url)
                if loose is None or (loose and skip):
                    continue
                score = (loose, skip, 0 if not skip or segs[0] == 'api' else 1)
                if best is None or score < best:
                    best, found = score, {fqn}
                elif score == best:
                    found.add(fqn)
                break
        if len(found) != 1:
            return None
        return Edge(id=None, from_fqn=raw.from_fqn, to_fqn=found.pop(), edge_type='ROUTE',
                    raw_expression=raw.raw_expression, file=raw.file, line=raw.line)

    @staticmethod
    def _binding_maps(rows: Iterable[Tuple[str, str, str, str]]) -> Tuple[
            Dict[str, str], Dict[str, str], Dict[str, str], Dict[str, str]]:
        """
        One concrete class per abstract, or none. A binding in the project's own
        code overrides the framework's (vendor/); two different concretes on the
        same side leave the abstract unbound -- the container would pick one by
        provider order, which is not knowable here.
        """
        seen: Dict[Tuple[str, str], Tuple[List[str], List[str]]] = {}
        for abstract, concrete, kind, file in rows:
            key = abstract if kind in ('key', 'auth') else abstract.lower()
            own, vendor = seen.setdefault((kind, key), ([], []))
            (vendor if '/vendor/' in '/' + file.replace('\\', '/') else own).append(concrete)
        maps: Dict[str, Dict[str, str]] = {'key': {}, 'class': {}, 'alias': {}, 'auth': {}}
        for (kind, key), (own, vendor) in seen.items():
            candidates = set(own or vendor)
            if len(candidates) == 1 and kind in maps:
                maps[kind][key] = candidates.pop()
        return maps['key'], maps['class'], maps['alias'], maps['auth']

    @property
    def js(self) -> 'JSResolver':
        if self._js is None:
            symbols, bindings = self._js_source
            self._js = JSResolver(self, symbols, bindings)
        return self._js

    def bound_class(self, cls: str) -> str:
        """`Contract` -> the class bound to it, followed through further bindings."""
        seen: Set[str] = set()
        while self.bound_classes and cls.lower() in self.bound_classes and cls.lower() not in seen:
            seen.add(cls.lower())
            cls = self.bound_classes[cls.lower()]
        return self._class(cls) or cls

    def container_key_class(self, key: str) -> Optional[str]:
        """
        Class the container builds for a string key: its binding, else a class
        of exactly that name (`app('Foo')` builds `Foo`), else None.
        """
        bound = self.bound_keys.get(key)
        if bound is not None:
            return self.bound_class(bound)
        cls = self._class(key.lstrip('\\'))
        return self.bound_class(cls) if cls else None

    def _inherits(self, cls: str, ancestor: str) -> bool:
        """`cls` is `ancestor` or extends it."""
        visited = {cls}
        queue = [cls]
        while queue:
            curr = queue.pop(0)
            if curr == ancestor:
                return True
            for nxt in self.parents.get(curr, []):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        return False

    def _uses_trait(self, cls: str, trait: str) -> bool:
        """`cls`, an ancestor, or a trait of either uses `trait`."""
        visited = {cls}
        queue = [cls]
        while queue:
            curr = queue.pop(0)
            if curr == trait:
                return True
            for nxt in self.traits.get(curr, []) + self.parents.get(curr, []):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        return False

    def container_target(self, raw: RawEdge) -> Optional[str]:
        """Class behind a `container` raw edge (see container_lookup), or None."""
        return self.container_class(raw.scope_class or '', raw.via_method or '',
                                    raw.current_ns or '', raw.file_aliases or {})

    def container_class(self, abstract: str, via: str, ns: str,
                        aliases: Dict[str, str]) -> Optional[str]:
        """Class the container builds for container_lookup()'s (abstract, via), or None."""
        if via in ('app', 'resolve'):
            fn = self.resolve_function(via, ns, aliases)
            if fn != f"global\\{via}" or fn in self.custom_helpers:
                return None
        elif not self.laravel:
            return None
        elif via and not self._inherits(self.resolve_class_name(via, ns, aliases),
                                        LARAVEL_APP_FACADE):
            return None
        if abstract.startswith("'"):
            return self.container_key_class(abstract[1:-1])
        return self.bound_class(self.resolve_class_name(abstract, ns, aliases))

    @staticmethod
    def _lower_map(fqns) -> Dict[str, Optional[str]]:
        out: Dict[str, Optional[str]] = {}
        for fqn in sorted(set(fqns)):
            key = fqn.lower()
            out[key] = None if key in out else fqn
        return out

    def _symbol(self, fqn: str) -> Optional[str]:
        """Canonical spelling of an indexed method/function FQN, or None."""
        if fqn in self.symbol_fqns:
            return fqn
        return self.symbol_lower.get(fqn.lower())

    def _class(self, fqn: str) -> Optional[str]:
        """Canonical spelling of an indexed class-like FQN, or None."""
        if fqn in self.class_fqns:
            return fqn
        return self.class_lower.get(fqn.lower())

    def _alias(self, aliases: Dict[str, str], name: str) -> Optional[str]:
        hit = aliases.get(name)
        if hit is not None or not aliases:
            return hit
        lowered = self._alias_lower.get(id(aliases))
        if lowered is None:
            lowered = {k.lower(): v for k, v in aliases.items()}
            self._alias_lower[id(aliases)] = lowered
        return lowered.get(name.lower())

    # --- Typed receivers: a type is (class, model). `model` is the Eloquent model
    # an Eloquent builder or relation works on (`Post::where()` -> (Builder, Post)),
    # which is what lets a scope further down the chain resolve.

    def eloquent_kind(self, cls: str) -> Optional[str]:
        """'model', 'builder' (Eloquent's), 'relation' or None, by ancestry."""
        kind = self._eloquent_kinds.get(cls, False)
        if kind is False:
            kind = ('model' if self._inherits(cls, ELOQUENT_MODEL)
                    else 'builder' if self._inherits(cls, ELOQUENT_BUILDER)
                    else 'relation' if self._inherits(cls, ELOQUENT_RELATION) else None)
            self._eloquent_kinds[cls] = kind
        return kind

    def element_container(self, cls: str) -> bool:
        """`cls` iterates over elements of one model (ELEMENT_CONTAINERS)."""
        found = self._containers.get(cls)
        if found is None:
            found = any(self._inherits(cls, c) for c in ELEMENT_CONTAINERS)
            self._containers[cls] = found
        return found

    def element_type(self, rt: Optional[Tuple[str, Optional[str]]]
                     ) -> Optional[Tuple[str, Optional[str]]]:
        """
        One element of `rt`: its model, when `rt` is a collection or paginator
        of a known model, or an Eloquent builder/relation (`->each(fn ($m) ...)`).
        """
        if rt is None or not rt[1] or rt[1].startswith(GUARD_TAG):
            return None
        if rt[0] == ARRAY_OF or self.element_container(rt[0]) \
                or self.eloquent_kind(rt[0]) in ('builder', 'relation') \
                or self._class(rt[0]) is None:
            # A built-in (`Generator`, `Traversable`) only carries a docblock's element.
            return (rt[1], None)
        return None

    def with_element(self, cls: str, elem: Optional[str]) -> Optional[Tuple[str, Optional[str]]]:
        """
        `(cls, elem)` for a type a docblock gives an element. An indexed
        class that holds no elements (`Foo|Bar[]`: a Foo, or Bars) drops it; an
        array of nothing known is no type.
        """
        if elem and cls != ARRAY_OF and self._class(cls) is not None \
                and not self.element_container(cls) \
                and self.eloquent_kind(cls) not in ('builder', 'relation'):
            elem = None
        if cls == ARRAY_OF and not elem:
            return None
        return (cls, elem or None)

    def chunk_type(self, rt: Optional[Tuple[str, Optional[str]]]
                   ) -> Optional[Tuple[str, Optional[str]]]:
        """Rows `->chunk(n, fn ($rows) ...)` passes: a collection of the query's model."""
        if rt is not None and self.eloquent_kind(rt[0]) == 'model':
            rt = (self._qualified(ELOQUENT_BUILDER), rt[0])   # `Post::chunk()`
        if rt is None or not rt[1] or self.eloquent_kind(rt[0]) not in ('builder', 'relation'):
            return None
        return (self._qualified(ELOQUENT_COLLECTION), rt[1])

    def _qualified(self, name: str) -> str:
        """Class for a type stored fully qualified in pass 1 (`\\Ns\\T`)."""
        name = name.lstrip('\\')
        return self._class(name) or name

    def _declared_type(self, declared: str, rt: Optional[Tuple[str, Optional[str]]]
                       ) -> Optional[Tuple[str, Optional[str]]]:
        """Type named by a stored return type, `rt` being the receiver's type."""
        if declared == 'static':
            return rt
        base, _, param = declared.partition('<')
        cls = ARRAY_OF if base == ARRAY_OF else self._qualified(base)
        model = self._qualified(param[:-1]) if param else None
        if model is not None:
            return self.with_element(cls, model)
        if model is None and rt is not None and self.eloquent_kind(cls) == 'builder':
            # `Model::query(): Builder` builds a query on the receiver's model. Not
            # so for a relation: `hasMany()` relates the receiver to another model.
            r_kind = self.eloquent_kind(rt[0])
            model = rt[0] if r_kind == 'model' else rt[1] if r_kind else None
        return (cls, model)

    def written_type(self, t: str, ns: str, aliases: Dict[str, str]
                     ) -> Tuple[Optional[str], Optional[str]]:
        """
        Type of a property as pass 1 stored it (`Foo`, `Collection<Foo>`,
        `#array<Foo>`), names resolved in the reading file. The class may be
        unresolvable (None): the property is typed, but not by a class we know.
        """
        base, elem = split_element(t)
        cls = ARRAY_OF if base is None else self.resolve_class_name(base, ns, aliases)
        if not elem or not cls:
            return (cls, None)
        return self.with_element(cls, self.resolve_class_name(elem, ns, aliases)) or (None, None)

    @staticmethod
    def _conditional_branch(declared: str, null_args: Optional[Tuple[bool, ...]]) -> Optional[str]:
        """
        The branch of a conditional_return() (`?N:Null:Other`) a call takes: Null
        when argument N is left out or a literal `null`, else Other. None when the
        branch names no class or the arguments' positions are unknown.
        """
        if null_args is None:
            return None
        idx, null_t, other_t = declared[1:].split(':', 2)
        i = int(idx)
        return (null_t if i >= len(null_args) or null_args[i] else other_t) or None

    def relation_property_type(self, cls: str, name: str) -> Optional[Tuple[str, Optional[str]]]:
        """`$post->comments` on a model: what its `comments()` relation loads."""
        if self.eloquent_kind(cls) != 'model':
            return None
        method = self._symbol(self.resolve_method_in_hierarchy(cls, name))
        rel = self.return_types.get(method) if method else None
        if not rel or '<' not in rel:
            return None
        base, _, related = rel.partition('<')
        if not (base.startswith(ELOQUENT_RELATIONS_NS)
                or self.eloquent_kind(self._qualified(base)) == 'relation'):
            return None     # `@return Collection<Post>` on a method: no relation
        model = self._qualified(related[:-1])
        if base.rsplit('\\', 1)[-1] in SINGULAR_RELATIONS:
            return (model, None)
        return (self._qualified(ELOQUENT_COLLECTION), model)

    def relation_property_target(self, raw: RawEdge) -> Optional[str]:
        """
        The method a `$model->name` read runs through __get: its accessor
        (`model_accessor`), else the relation it loads; for a
        write (`via_method` 'set'), its mutator. None: not a model, a declared
        property shadows it, a cast attribute shadows the relation, or neither
        exists.
        """
        rt = self.receiver_type(raw.receiver, raw)
        name = raw.method_name or ''
        if rt is None or rt[1] is not None or not rt[0] \
                or self.eloquent_kind(rt[0]) != 'model' \
                or self.prop_type_in_hierarchy(rt[0], '$' + name):
            return None
        write = raw.via_method == 'set'
        accessor = self.model_accessor(rt[0], name, write)
        if accessor is not None or write:
            return accessor
        if self.relation_property_type(rt[0], name) is None \
                or self.cast_concrete(rt[0], name) is not None:
            return None
        return self.resolve_method_in_hierarchy(rt[0], name)

    def _callable_target(self, spec: str) -> str:
        """`Listener::handle` as registered -> the method that runs (`__invoke` without a `handle`)."""
        cls, _, method = spec.rpartition('::')
        cls = self._class(cls) or cls
        hit = self._symbol(self.resolve_method_in_hierarchy(cls, method))
        if hit is None and method == 'handle':
            hit = self._symbol(self.resolve_method_in_hierarchy(cls, '__invoke'))
        return hit or f"{cls}::{method}"

    def listener_targets(self, event: str) -> List[str]:
        """Listener methods of `event`: registered ones, then discovered ones, once each."""
        key = event.lower()
        found = [self._callable_target(s) for s in self.listeners.get(key, [])]
        found += sorted(self._callable_target(s) for s in self.found_listeners.get(key, []))
        return list(dict.fromkeys(found))

    def job_handler(self, job: str) -> Optional[str]:
        """The method a dispatched job runs: `handle`, else `__invoke`; None when neither is indexed."""
        hit = self._symbol(self.resolve_method_in_hierarchy(job, 'handle'))
        return hit or self._symbol(self.resolve_method_in_hierarchy(job, '__invoke'))

    def dispatch_edges(self, raw: RawEdge) -> List[Edge]:
        """
        A dispatched event's or job's CALLS edges: one per listener of an
        event, the job's handler for a job. `X::dispatch()` is an event when X
        uses the events Dispatchable trait, a job with the bus one; a bare
        `->dispatch(new X)` is an event when X has listeners, else a job.
        """
        cls = self.resolve_class_name(raw.scope_class or '', raw.current_ns or '',
                                      raw.file_aliases or {})
        via = raw.via_method
        if via == 'static':
            via = 'event' if self._uses_trait(cls, EVENT_DISPATCHABLE) else \
                'job' if self._uses_trait(cls, BUS_DISPATCHABLE) else None
        targets: List[str] = []
        if via in ('event', 'either'):
            targets = self.listener_targets(cls)
        if via == 'job' or (via == 'either' and not targets):
            handler = self.job_handler(cls)
            targets = [handler] if handler else []
        return [Edge(id=None, from_fqn=raw.from_fqn, to_fqn=t, edge_type='CALLS',
                     raw_expression=raw.raw_expression, file=raw.file, line=raw.line)
                for t in targets]

    def policy_for(self, model: str) -> Optional[str]:
        """
        The policy Gate::getPolicyFor() finds for `model`: a registered one, else
        `<Ns prefix>\\Policies\\<Model>Policy` from the longest prefix down, else
        one registered for a parent class.
        """
        lowered = model.lower()
        for abstract, policy in self.policy_rows:
            if abstract.lower() == lowered:
                return self._class(policy) or policy
        *dirs, base = model.split('\\')
        for i in range(len(dirs), 0, -1):
            hit = self._class('\\'.join(dirs[:i]) + '\\Policies\\' + base + 'Policy')
            if hit:
                return hit
        for abstract, policy in self.policy_rows:
            if self._inherits(model, self._class(abstract) or abstract):
                return self._class(policy) or policy
        return None

    def ability_target(self, raw: RawEdge) -> Optional[str]:
        """
        What an ability check runs: the policy method for the model
        argument (`update`; `edit-post` -> `editPost`), else the callable
        `Gate::define` gave the ability, else None.
        """
        ability = raw.method_name or ''
        rt = self.receiver_type(raw.receiver, raw) if raw.receiver is not None else None
        if rt is not None and rt[0] and rt[1] is None:
            policy = self.policy_for(rt[0])
            if policy is not None:
                studly = _studly(ability)
                method = studly[:1].lower() + studly[1:] if '-' in ability else ability
                hit = self._symbol(self.resolve_method_in_hierarchy(policy, method))
                if hit is not None:
                    return hit
        spec = self.gate_abilities.get(ability)
        return self._callable_target(spec) if spec else None

    def model_accessor(self, cls: str, attr: str, write: bool) -> Optional[str]:
        """
        What getAttribute()/setAttribute() call for `attr` on model `cls`, as
        Laravel checks it: `get{Studly}Attribute` (`set...` for a write), else a
        `{camel}()` method returning `Attribute` -- reads only, since whether it
        has a setter is known at runtime. Wins over casts and relations.
        """
        studly = _studly(attr)
        hit = self._symbol(self.resolve_method_in_hierarchy(
            cls, f"{'set' if write else 'get'}{studly}Attribute"))
        if hit is not None or write or not studly:
            return hit
        hit = self._symbol(self.resolve_method_in_hierarchy(cls, studly[0].lower() + studly[1:]))
        rt = self.return_types.get(hit) if hit else None
        return hit if rt and self._qualified(rt) == ELOQUENT_ATTRIBUTE else None

    def relation_name_target(self, raw: RawEdge) -> Optional[str]:
        """
        The relation method the last segment of `with('a.b')`'s path names,
        looked up on the receiver's model -- a model, a builder or
        relation on one, or an Eloquent collection of them for the load*
        methods -- and, for later segments, on the model each relation before
        it relates to. None when one of them is unknown or not a method.
        """
        rt = self.receiver_type(raw.receiver, raw)
        if rt is None or not rt[0]:
            return None
        kind = self.eloquent_kind(rt[0])
        if kind == 'model' and rt[1] is None:
            model: Optional[str] = rt[0]
        elif kind in ('builder', 'relation') \
                or (self._inherits(rt[0], self._qualified(ELOQUENT_COLLECTION))
                    and (raw.via_method or '').startswith('load')):
            model = rt[1]
        else:
            return None
        target = None
        for name in (raw.method_name or '').split('.'):
            if not model or model.startswith(GUARD_TAG) or self.eloquent_kind(model) != 'model':
                return None
            target = self._symbol(self.resolve_method_in_hierarchy(model, name))
            if target is None:
                return None
            rel = self.return_types.get(target)
            model = self._qualified(rel.partition('<')[2][:-1]) if rel and '<' in rel else None
        return target

    def cast_concrete(self, cls: str, attr: str) -> Optional[str]:
        """
        What model_cast_edges recorded for `$model->attr`: the nearest class in
        the hierarchy that casts the attribute decides; with none, `created_at`
        and `updated_at` are dates (as is `deleted_at` under SoftDeletes). ''
        for a known attribute of no class type, None when nothing casts it or
        `cls` is not a model.
        """
        if self.eloquent_kind(cls) != 'model':
            return None
        visited = {cls}
        queue = [cls]
        while queue:
            curr = queue.pop(0)
            concrete = self.casts.get(curr, {}).get(attr)
            if concrete is not None:
                return concrete
            for nxt in self.parents.get(curr, []):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        if attr in TIMESTAMP_ATTRIBUTES or (
                attr == 'deleted_at' and self._uses_trait(cls, SOFT_DELETES_TRAIT)):
            return CARBON
        return None

    def cast_type(self, concrete: str) -> Optional[Tuple[str, Optional[str]]]:
        """
        Type of a cast_concrete() value. A cast class counts when it is an
        indexed enum, a framework cast (CAST_CLASS_TYPES), or a caster whose
        `get()` declares a class.
        """
        if not concrete:
            return None
        if not concrete.startswith(CAST_CLASS_PREFIX):
            return (self._qualified(concrete), None)
        caster = self._qualified(concrete[len(CAST_CLASS_PREFIX):])
        mapped = CAST_CLASS_TYPES.get(caster.lower())
        if mapped is not None:
            return (self._qualified(mapped), None)
        if caster in self.enum_fqns:
            return (caster, None)
        get = self._symbol(self.resolve_method_in_hierarchy(caster, 'get'))
        declared = self.return_types.get(get) if get else None
        if not declared or declared == 'static' or declared.startswith('?'):
            return None
        return self._declared_type(declared, None)

    def receiver_type(self, desc: Optional[Tuple], raw: RawEdge,
                      depth: int = 0) -> Optional[Tuple[str, Optional[str]]]:
        """Type of a receiver_desc() descriptor, or None when it is not known."""
        if desc is None or depth > 40:
            return None
        ns = raw.current_ns or ''
        aliases = raw.file_aliases or {}
        kind = desc[0]
        if kind == 'class':
            cls = self.resolve_class_name(desc[1], ns, aliases)
            return (cls, None) if cls else None
        if kind == 'parent':
            parents = self.parents.get(raw.current_class or '')
            return (parents[0], None) if parents else None
        if kind == 'container':
            cls = self.container_class(desc[1], desc[2], ns, aliases)
            return (cls, None) if cls else None
        if kind == 'prop':
            recv = self.receiver_type(desc[1], raw, depth + 1)
            if recv is None or recv[0] == ARRAY_OF:
                return None
            declared = desc[3] or self.prop_type_in_hierarchy(recv[0], desc[2])
            if declared:
                return self.written_type(declared, ns, aliases)
            # A cast attribute shadows a relation of the same name, as in getAttribute().
            concrete = self.cast_concrete(recv[0], desc[2][1:])
            if concrete is not None:
                return self.cast_type(concrete)
            return self.relation_property_type(recv[0], desc[2][1:])
        if kind == 'call':
            recv = self.receiver_type(desc[1], raw, depth + 1)
            if recv is None or recv[0] == ARRAY_OF:
                return None
            hit, res = self.call_target(recv, desc[2])
            declared = self.return_types.get(hit)
            if declared and declared.startswith('?'):
                # `$request->file('x')`: the branch the arguments pick.
                branch = self._conditional_branch(declared, desc[3] if len(desc) > 3 else None)
                res = self._declared_type(branch, None) if branch else None
            if len(desc) > 4:
                return self.auth_call_type(recv, hit, desc[2].lower(), desc[4]) or res
            return res
        if kind == 'func':
            fn = self.resolve_function(desc[1], ns, aliases)
            declared = self.return_types.get(fn) if fn else None
            if fn and not declared and fn in self.inferred_returns:
                return self.inferred_type(fn)
            if declared and declared.startswith('?'):
                declared = self._conditional_branch(declared, desc[2])
            if not declared or declared == 'static':
                return None
            res = self._declared_type(declared, None)
            if len(desc) > 3 and desc[3] and res is not None and res[0] in AUTH_GUARDS:
                return (res[0], GUARD_TAG + desc[3])   # `auth('admin')`
            return res
        if kind == 'query':
            recv = self.receiver_type(desc[1], raw, depth + 1)
            if recv is None:
                return None
            r_kind = self.eloquent_kind(recv[0])
            if r_kind == 'model':
                return (self._qualified(ELOQUENT_BUILDER), recv[0])
            if r_kind == 'relation':
                return (self._qualified(ELOQUENT_BUILDER), recv[1])
            return recv
        if kind == 'scope':
            cls = self.receiver_type(('class', desc[1]), raw, depth + 1)
            if cls is not None and self.eloquent_kind(cls[0]) == 'model':
                return (self._qualified(ELOQUENT_BUILDER), cls[0])
            return self.receiver_type(('class', desc[2]), raw, depth + 1) if desc[2] else None
        if kind in ('elem', 'chunk'):
            # (kind, Collection, Prior): Prior is what the variable was before (an
            # earlier assignment, an outer variable of the same name), used when
            # the element is not known -- what cgm said before it typed elements.
            found = self.element_type(self.receiver_type(desc[1], raw, depth + 1)) \
                if kind == 'elem' else self.chunk_type(self.receiver_type(desc[1], raw, depth + 1))
            if found is None and len(desc) > 2 and desc[2]:
                return self.receiver_type(desc[2], raw, depth + 1)
            return found
        if kind == 'or':
            return self.receiver_type(desc[1], raw, depth + 1) \
                or self.receiver_type(desc[2], raw, depth + 1)
        if kind == 'either':
            # `a ?? b`: one type when both sides agree. An element type
            # one side lacks (`$posts ?? collect()`) is the other side's.
            a = self.receiver_type(desc[1], raw, depth + 1)
            b = self.receiver_type(desc[2], raw, depth + 1)
            if a is None or b is None or a[0] != b[0]:
                return None
            if a[1] is None or b[1] is None or a[1] == b[1]:
                return (a[0], a[1] or b[1])
            return (a[0], None)
        if kind == 'of':
            # ('of', Base, Elem): a docblock's `Collection<Foo>` / `Foo[]` (Base None).
            cls = self.resolve_class_name(desc[1], ns, aliases) if desc[1] else ARRAY_OF
            return self.with_element(cls, self.resolve_class_name(desc[2], ns, aliases)) \
                if cls else None
        if kind == 'with_elem':
            # ('with_elem', Desc, Elem): `@var Foo[] $x` on a value typed by Desc.
            inner = self.receiver_type(desc[1], raw, depth + 1) if desc[1] else None
            elem = self.resolve_class_name(desc[2], ns, aliases)
            if inner is None:
                return self.with_element(ARRAY_OF, elem)
            if inner[1] is None and (inner[0] == ARRAY_OF or self.element_container(inner[0])
                                     or self._class(inner[0]) is None):
                # A built-in (`Generator`, `ArrayIterator`) holds what the tag says.
                return (inner[0], elem)
            return inner
        if kind == 'rel_query':
            return self.relation_query_type(
                self.receiver_type(desc[1], raw, depth + 1) if desc[1] else None, desc[2])
        if kind == 'viewvar':
            if desc[1] == '$this':
                cls = self.livewire_component(raw.file)
                return (cls, None) if cls else None
            state = self.view_var_type(raw.file, desc[1])
            return state if isinstance(state, tuple) else None
        return None

    def _view_site_map(self) -> Dict[str, List[Tuple[Optional[Dict[str, Optional[Tuple]]],
                                                     bool, str, RawEdge]]]:
        """
        View file -> the sites rendering it: (variables passed, None when not
        readable; whether it also sees the renderer's variables; the renderer's
        file; a RawEdge carrying the renderer's class, namespace and imports).
        """
        if self._view_sites is None:
            Site = Tuple[Optional[Dict[str, Optional[Tuple]]], bool, str, RawEdge]
            sites: Dict[str, List[Site]] = {}
            # `View::share` data per application root; `$view->with()` per composer class.
            shared: Dict[str, List[Site]] = {}
            composed: Dict[str, List[Site]] = {}
            for names_json, payload_json, file in self._view_data_rows:
                try:
                    names, payload = json.loads(names_json), json.loads(payload_json)
                except ValueError:
                    continue
                ctx = RawEdge(from_fqn='', to_fqn=None, edge_type='', raw_expression=None,
                              file=file, line=0, kind='', current_class=payload['cls'],
                              current_ns=payload['ns'], file_aliases=payload['aliases'])
                data = None if payload['opaque'] else \
                    {var: _as_tuple(d) for var, d in payload['vars']}
                site = (data, payload['inherit'], file, ctx)
                root = app_root(file)
                if names == ['*']:
                    shared.setdefault(root, []).append(site)
                    continue
                if len(names) == 1 and names[0].startswith('@'):
                    composed.setdefault(names[0][1:], []).append(site)
                    continue
                target = next((f for n in names for f in self._view_files(n, root)
                               if f in self.symbol_fqns), None)
                if target is not None:
                    sites.setdefault(target[len('file:'):], []).append(site)
            # A Livewire component's view sees its public properties.
            for view, comps in self.livewire_views().items():
                for cls in comps:
                    file = self.class_files.get(cls, '')
                    ctx = RawEdge(from_fqn='', to_fqn=None, edge_type='', raw_expression=None,
                                  file=file, line=0, kind='', current_class=cls,
                                  current_ns=cls.rpartition('\\')[0], file_aliases={})
                    data = {p: ('prop', ('class', '\\' + cls), p, None)
                            for p in self.livewire_props(cls)}
                    sites.setdefault(view, []).append((data, False, file, ctx))
            if shared or composed:
                for fqn in sorted(self.symbol_fqns):
                    if not (fqn.startswith('file:') and fqn.endswith('.blade.php')):
                        continue
                    view = fqn[len('file:'):]
                    root = app_root(view)
                    base = posixpath.join(root, 'resources/views') + '/'
                    extra = list(shared.get(root, ()))
                    if view.startswith(base):
                        name = view[len(base):-len('.blade.php')].replace('/', '.')
                        for pattern, cls, reg_file in self._view_composers:
                            if app_root(reg_file) == root and fnmatch.fnmatchcase(name, pattern):
                                extra.extend(composed.get(cls, ()))
                    if extra:
                        sites.setdefault(view, []).extend(extra)
            self._view_sites = sites
        return self._view_sites

    def _project_class(self, cls: str) -> bool:
        file = self.class_files.get(cls)
        return file is not None and '/vendor/' not in '/' + file.replace('\\', '/')

    def livewire_views(self) -> Dict[str, List[str]]:
        """
        View file -> the Livewire components rendering it: the view `render()`
        names (the class's own, else its nearest ancestor's), or by convention
        `livewire.<kebab-path>` when no project `render()` exists. A `render()` whose
        view name is computed gives no view.
        """
        if self._livewire_views is None:
            rows: Dict[str, List[Tuple[List[str], str]]] = {}
            for cls, names_json, file in self._livewire_rows:
                try:
                    names = json.loads(names_json)
                except ValueError:
                    continue
                rows.setdefault(cls, []).append((names, app_root(file)))
            out: Dict[str, Set[str]] = {}
            for cls in sorted(self.class_fqns - self.trait_fqns - self.interface_fqns):
                if cls == LIVEWIRE_COMPONENT or not self._inherits(cls, LIVEWIRE_COMPONENT):
                    continue
                found = rows.get(cls) or next(
                    (rows[c] for c, _ in self._ancestry(cls) if c in rows), None)
                if found is None:
                    render = self.resolve_method_in_hierarchy(cls, 'render')
                    if self._symbol(render) is not None \
                            and self._project_class(render.rpartition('::')[0]):
                        continue
                    name = livewire_default_view(cls)
                    if name is None:
                        continue
                    found = [([name], app_root(self.class_files.get(cls, '')))]
                for names, root in found:
                    target = next((f for n in names for f in self._view_files(n, root)
                                   if f in self.symbol_fqns), None)
                    if target is not None:
                        out.setdefault(target[len('file:'):], set()).add(cls)
            self._livewire_views = {v: sorted(c) for v, c in out.items()}
        return self._livewire_views

    def _class_templates(self, cls: str) -> Set[str]:
        """the template names `cls`'s getTemplate() loads when called with no name: the
        nearest getTemplate() up the `extends` chain, following `parent::getTemplate()`."""
        out: Set[str] = set()
        curr: Optional[str] = cls
        seen: Set[str] = set()
        while curr is not None and curr not in seen:
            seen.add(curr)
            row = self._form_template_rows.get(curr)
            parents = self.parents.get(curr, [])
            if row is None:
                curr = parents[0] if parents else None
                continue
            for n in row.get('names', ()):
                if n.startswith(TEMPLATE_PROP):
                    n = self._template_prop(cls, n[len(TEMPLATE_PROP):]) or ''
                n = n.replace(TEMPLATE_RUNTIME_CLASS, cls).lstrip('/')
                n = n[:-len('.js')] if n.endswith('.js') else n
                if n:
                    out.add(n)
            if row.get('self'):
                out.add(cls)
            if not row.get('inherit'):
                break
            curr = parents[0] if parents else None
        return out

    def _template_prop(self, cls: str, prop: str) -> Optional[str]:
        """The literal default of `$prop` on `cls` or the nearest ancestor declaring it."""
        for c in itertools.chain((cls,), (a for a, _ in self._ancestry(cls))):
            if f"{c}::${prop}" in self.symbol_fqns:
                return self._template_props.get(f"{c}::${prop}")
        return None

    def template_forms(self, name: str) -> Set[str]:
        """the classes whose getTemplate() loads template `name`, or one that pastes it
        (`//T:{k:name}`), transitively."""
        if self._template_forms is None:
            direct: Dict[str, Set[str]] = {}
            # Not `- interface_fqns`: an IDE stub may declare an interface of the same name.
            for cls in sorted(self.class_fqns - self.trait_fqns):
                for t in self._class_templates(cls):
                    direct.setdefault(t, set()).add(cls)
            closed: Dict[str, Set[str]] = {}
            for t in set(direct) | set(self._tpl_includers):
                forms: Set[str] = set()
                todo, seen = [t], {t}
                while todo:
                    cur = todo.pop()
                    forms |= direct.get(cur, set())
                    for inc in self._tpl_includers.get(cur, ()):
                        if inc not in seen:
                            seen.add(inc)
                            todo.append(inc)
                closed[t] = forms
            self._template_forms = closed
        return self._template_forms.get(name, set())

    def form_event_edges(self, raw: RawEdge) -> List[Edge]:
        """`doAjax({source: 'form', event: ...})` in a template -> the `handleRequest`
        each form rendering it runs (its own or inherited, in-index only), and with a literal
        event the `on<Event>()` method an event_method dispatch reaches. The server picks
        the form by the request's id, so every form of the template is a possible target."""
        name = raw.scope_class or ''
        if name not in self._form_handlers:
            targets: Set[str] = set()
            for cls in self.template_forms(name):
                hit = self._symbol(self.resolve_method_in_hierarchy(cls, 'handleRequest'))
                if hit is not None:
                    targets.add(hit)
            self._form_handlers[name] = sorted(targets)
        targets = list(self._form_handlers[name])
        event = raw.method_name
        if event:
            # `on<Event>()` when a handleRequest up the chain dispatches that way.
            found: Set[str] = set()
            for cls in self.template_forms(name):
                prefix = next((self._event_methods[c] for c in itertools.chain(
                    (cls,), (a for a, _ in self._ancestry(cls))) if c in self._event_methods),
                    None)
                if prefix is not None:
                    hit = self._symbol(self.resolve_method_in_hierarchy(
                        cls, prefix + event[:1].upper() + event[1:]))
                    if hit is not None:
                        found.add(hit)
            targets.extend(sorted(found - set(targets)))
        return [Edge(id=None, from_fqn=raw.from_fqn, to_fqn=t, edge_type='CALLS',
                     raw_expression=raw.raw_expression, file=raw.file, line=raw.line)
                for t in targets]

    def livewire_component(self, view_file: str) -> Optional[str]:
        """
        The Livewire component a view belongs to: the one rendering it, or for an
        include or a layout, the one every view including it belongs to. None when
        there is none or several.
        """
        if view_file in self._livewire_cache:
            return self._livewire_cache[view_file]
        if view_file in self._livewire_stack:
            return None
        comps = self.livewire_views().get(view_file)
        if comps is not None:
            result = comps[0] if len(comps) == 1 else None
        else:
            self._livewire_stack.add(view_file)
            try:
                parents = {self.livewire_component(file)
                           for _data, inherit, file, _ctx in self._view_site_map().get(view_file, ())
                           if inherit}
            finally:
                self._livewire_stack.discard(view_file)
            result = parents.pop() if len(parents) == 1 else None
        if not self._livewire_stack:
            self._livewire_cache[view_file] = result
        return result

    def livewire_props(self, cls: str) -> List[str]:
        """Public instance properties (`$name`) of a component and its project ancestors and traits."""
        out: Set[str] = set()
        seen: Set[str] = set()
        stack = [cls]
        while stack:
            c = stack.pop()
            if c in seen or c == LIVEWIRE_COMPONENT or not self._project_class(c):
                continue
            seen.add(c)
            out.update(self.public_props.get(c, ()))
            stack.extend(self.parents.get(c, ()))
            stack.extend(self.traits.get(c, ()))
        return sorted(out)

    def view_var_type(self, view_file: str, var: str) -> Any:
        """
        Type of a view's variable: what every site rendering the view passes it,
        when they agree. A site that does not pass it does not count; an
        include or a layout counts the variables of the view rendering it. Returns
        the type, VIEW_VAR_ABSENT (nothing passes it) or VIEW_VAR_UNKNOWN (a site
        passes something untyped, sites disagree, or the data is not readable).
        """
        key = (view_file, var)
        top = not self._view_var_stack
        if key in self._view_var_cache:
            return self._view_var_cache[key]
        if key in self._view_var_stack:
            return VIEW_VAR_UNKNOWN
        self._view_var_stack.add(key)
        result: Any = VIEW_VAR_ABSENT
        try:
            for data, inherit, file, ctx in self._view_site_map().get(view_file, ()):
                if data is None:
                    result = VIEW_VAR_UNKNOWN
                    break
                if var in data:
                    t = self.receiver_type(data[var], ctx) if data[var] is not None else None
                    state = VIEW_VAR_UNKNOWN if t is None else t
                elif inherit:
                    state = self.view_var_type(file, var)
                else:
                    continue
                if state is VIEW_VAR_ABSENT:
                    continue
                if state is VIEW_VAR_UNKNOWN or (result is not VIEW_VAR_ABSENT
                                                 and result != state):
                    result = VIEW_VAR_UNKNOWN
                    break
                result = state
        finally:
            self._view_var_stack.discard(key)
        if top:  # inside a cycle an answer depends on where the walk entered it
            self._view_var_cache[key] = result
        return result

    def _auth_guard(self, rt: Tuple[str, Optional[str]]) -> Optional[str]:
        """
        Guard an auth object stands for: its tag (`auth('admin')`,
        `->guard('admin')`), '' for the auth manager or facade (they proxy to
        the default guard), None when not known.
        """
        if rt[1] and rt[1].startswith(GUARD_TAG):
            return rt[1][len(GUARD_TAG):]
        if any(self._inherits(rt[0], f) for f in AUTH_FACTORIES):
            return ''
        return None

    def auth_call_type(self, rt: Tuple[str, Optional[str]], hit: str, method: str,
                       guard_arg: Optional[str]) -> Optional[Tuple[str, Optional[str]]]:
        """
        Laravel auth calls config/auth.php types: `->guard($name)` on the auth
        manager is a stateful guard tagged with the guard's name ('' = default);
        `->user()` on a guard, the manager or the facade, and `$request->user($g)`,
        is that guard's user model when it is indexed. None to keep the declared
        return type.
        """
        if not self.auth_models:
            return None
        if method == 'guard':
            if self._auth_guard(rt) != '':
                return None
            name = GUARD_TAG + guard_arg if guard_arg is not None else None
            return (self._qualified(AUTH_STATEFUL_GUARD), name)
        guard = guard_arg if hit == HTTP_REQUEST_USER else self._auth_guard(rt)
        model = self.auth_models.get(guard) if guard is not None else None
        # A model the code does not declare (config copied from another app) types nothing.
        cls = self._class(model) if model else None
        return (cls, None) if cls else None

    def relation_query_type(self, recv: Optional[Tuple[str, Optional[str]]], path: str
                            ) -> Optional[Tuple[str, Optional[str]]]:
        """
        Query a closure gets in `whereHas('posts.comments', fn ($q) ...)` called on
        `recv`: a builder on the last related model, the model left unknown when a
        relation on the way does not say what it relates to. None for a receiver
        that is known and not Eloquent.
        """
        model = None
        if recv is not None:
            r_kind = self.eloquent_kind(recv[0])
            if r_kind is None:
                return None
            model = recv[0] if r_kind == 'model' else recv[1]
        for name in path.split('.'):
            if model is None:
                break
            method = self._symbol(self.resolve_method_in_hierarchy(model, name))
            rel = self.return_types.get(method) if method else None
            model = self._qualified(rel.partition('<')[2][:-1]) if rel and '<' in rel else None
        return (self._qualified(ELOQUENT_BUILDER), model)

    def call_target(self, rt: Tuple[str, Optional[str]], method: str
                    ) -> Tuple[str, Optional[Tuple[str, Optional[str]]]]:
        """
        _call_target(), keeping track of the model a collection holds:
        a query's `get()`/`paginate()` and `Model::all()` hold the query's
        model; a collection's `first()` is one of them, its `filter()` & co.
        hold the same ones, and any other method drops the element.
        """
        to, res = self._call_target(rt, method)
        m = method.lower()
        if not rt[1]:
            if m == 'all' and self.eloquent_kind(rt[0]) == 'model':
                return to, (res[0] if res else self._qualified(ELOQUENT_COLLECTION), rt[0])
            return to, res
        if rt[1].startswith(GUARD_TAG):
            return to, res
        if self.element_container(rt[0]):
            if m in COLLECTION_ELEMENT_METHODS:
                return to, (rt[1], None)
            if m in COLLECTION_SAME_METHODS:
                if res is None:
                    return to, rt
                if self.element_container(res[0]):
                    return to, (res[0], rt[1])
                return to, res
            if res is not None and res[1] == rt[1]:
                return to, (res[0], None)
            return to, res
        if m in BUILDER_COLLECTION_METHODS \
                and self.eloquent_kind(rt[0]) in ('builder', 'relation'):
            if res is None and m in ('get', 'findmany'):
                res = (self._qualified(ELOQUENT_COLLECTION), None)
            if res is not None:
                return to, (res[0], rt[1])
        return to, res

    def _call_target(self, rt: Tuple[str, Optional[str]], method: str
                     ) -> Tuple[str, Optional[Tuple[str, Optional[str]]]]:
        """
        (callee FQN, type it returns) for `method` called on an object of type
        `rt`: the class hierarchy, then Eloquent's magic, then facade/@mixin
        forwarding; a miss is `Class::method` (external), returning nothing known.
        """
        cls = rt[0]
        hit = self._symbol(self.resolve_method_in_hierarchy(cls, method)) \
            or self._dynamic_where(cls, method)
        if hit is None:
            kind = self.eloquent_kind(cls)
            if kind is not None:
                found = self._eloquent_call(rt, kind, method)
                if found is not None:
                    return found
            if self.forwards:
                hit = self.forward_static_call(cls, method)
        if hit is None and self.bound_classes:
            # A contract without the method (`auth()` -> `Auth\Factory`, then
            # `->user()`): the object came out of the container, so its bound class.
            bound = self.bound_class(cls)
            if bound != cls:
                found = self.call_target((bound, rt[1]), method)
                if self._symbol(found[0]) is not None or found[1] is not None:
                    return found
                return self._magic_call(rt, method) or found
        if hit is None:
            return (self._interface_call(rt, method) or self._magic_call(rt, method)
                    or self._builtin_call(rt, method) or (f"{cls}::{method}", None))
        return hit, self._returned(hit, rt, method)

    def _dynamic_where(self, cls: str, method: str) -> Optional[str]:
        """`whereEmail()` on the query builder -> its dynamicWhere, or None."""
        if len(method) > 5 and method[:5].lower() == 'where' \
                and self._inherits(cls, QUERY_BUILDER):
            return self._symbol(QUERY_DYNAMIC_WHERE)
        return None

    def _ancestry(self, cls: str) -> Iterator[Tuple[str, bool]]:
        """
        `cls`'s ancestors breadth-first -- traits, parents, then implemented
        interfaces, each followed on -- as (ancestor, whether a class extends it).
        An ancestor that is not indexed is yielded and not followed (nothing is
        known about its own ancestors).
        """
        visited = {cls}
        queue = [cls]
        while queue:
            curr = queue.pop(0)
            extends = self.parents.get(curr, [])
            is_class = curr not in self.interface_fqns
            for nxt in self.traits.get(curr, []) + extends + self.interfaces.get(curr, []):
                if nxt not in visited:
                    visited.add(nxt)
                    yield nxt, is_class and nxt in extends
                    if self._class(nxt) is not None:
                        queue.append(nxt)

    def _interface_call(self, rt: Tuple[str, Optional[str]], method: str
                        ) -> Optional[Tuple[str, Optional[Tuple[str, Optional[str]]]]]:
        """
        A method only an indexed interface the class implements declares (an
        abstract class leaving it to subclasses): (`Iface::method`, its type), or None.
        """
        if not self.interfaces:
            return None
        for anc, _ in self._ancestry(rt[0]):
            if self._class(anc) in self.interface_fqns:
                hit = self._symbol(f"{anc}::{method}")
                if hit is not None:
                    return hit, self._returned(hit, rt, method)
        return None

    def _builtin_call(self, rt: Tuple[str, Optional[str]], method: str
                      ) -> Optional[Tuple[str, Optional[Tuple[str, Optional[str]]]]]:
        """
        A method the class inherits from a PHP built-in or other unindexed
        ancestor (`Carbon` -> `DateTime::format`): (`Ancestor::method`, its type),
        or None. The nearest ancestor BUILTIN_CLASS_METHODS says declares it wins;
        a parent class that table does not know counts only when it is the sole
        one left and no indexed ancestor has `__call` to take the call instead.
        An unknown interface never does: a declared type that is an interface
        without the method is more likely too general (`getFields(): Fields`
        holding a subtype) than the method living on one of its parents.
        """
        name = method.lower()
        unknown: List[str] = []
        magic = self._symbol(f"{rt[0]}::__call") is not None
        for anc, extended in self._ancestry(rt[0]):
            if self._class(anc) is not None:
                magic = magic or self._symbol(f"{anc}::__call") is not None
                continue
            known = BUILTIN_CLASS_METHODS.get(anc.lower())
            if known is None:
                if extended:
                    unknown.append(anc)
            elif name in known:
                return f"{anc}::{method}", rt if name in BUILTIN_STATIC_METHODS else None
        if len(unknown) == 1 and not magic:
            return f"{unknown[0]}::{method}", None
        return None

    def _magic_call(self, rt: Tuple[str, Optional[str]], method: str
                    ) -> Optional[Tuple[str, Optional[Tuple[str, Optional[str]]]]]:
        """
        A method only a `@method` tag declares, on the class, its traits or its
        ancestors (an interface's parents included): (`Class::name`, its type),
        or None. The target is no indexed symbol -- the call lands in __call.
        """
        if not self.magic:
            return None
        name = method.lower()
        for curr in itertools.chain((rt[0],), (a for a, _ in self._ancestry(rt[0]))):
            hit = self.magic.get(curr, {}).get(name)
            if hit is not None:
                fqn, declared = hit
                if declared == 'static':
                    return fqn, rt
                return fqn, self._declared_type(declared, rt) if declared else None
        return None

    def _returned(self, hit: str, rt: Tuple[str, Optional[str]], method: str
                  ) -> Optional[Tuple[str, Optional[str]]]:
        if rt[1] and method.lower() in BUILDER_MODEL_METHODS \
                and self.eloquent_kind(rt[0]) in ('builder', 'relation'):
            return (rt[1], None)
        declared = self.return_types.get(hit)
        if declared:
            # A conditional_return() needs the call's arguments: receiver_type() picks it.
            return None if declared.startswith('?') else self._declared_type(declared, rt)
        return self.inferred_type(hit)

    def inferred_type(self, fqn: str) -> Optional[Tuple[str, Optional[str]]]:
        """
        Type of an inferred_return() of `fqn`: the one type all its returns
        agree on, else None. A cycle (`a()` returns `b()` returns `a()`) gives
        None for the call that closes it; only a type computed outside any open
        cycle (or at the outermost call) is cached, so the answer does not
        depend on which call came first.
        """
        if fqn in self._inferred_types:
            return self._inferred_types[fqn]
        payload = self.inferred_returns.get(fqn)
        if payload is None:
            return None
        if fqn in self._inferring or len(self._inferring) >= MAX_INFERRED_DEPTH:
            self._inferring_cycle = True
            return None
        outer_cycle, self._inferring_cycle = self._inferring_cycle, False
        self._inferring.add(fqn)
        try:
            data = json.loads(payload)
            ctx = RawEdge(fqn, None, 'CALLS', None, '', 0, 'chain', current_class=data['cls'],
                          current_ns=data['ns'], file_aliases=data['a'])
            found: Set[Tuple[str, Optional[str]]] = set()
            for desc in data['r']:
                t = self.receiver_type(_as_tuples(desc), ctx)
                if t is None:
                    found.clear()
                    break
                found.add(t)
            res = found.pop() if len(found) == 1 else None
        finally:
            self._inferring.discard(fqn)
        if not self._inferring_cycle or not self._inferring:
            self._inferred_types[fqn] = res
        self._inferring_cycle = self._inferring_cycle or outer_cycle
        return res

    def _eloquent_call(self, rt: Tuple[str, Optional[str]], kind: str, method: str
                       ) -> Optional[Tuple[str, Optional[Tuple[str, Optional[str]]]]]:
        """
        A method the class does not declare, the way Eloquent's `__call` routes it:
        a model (`Post::where()`, `$post->where()`) starts a query on itself; a
        builder tries the model's local scope (`active()` -> `scopeActive`) before
        its @mixin (the query builder); a relation forwards to a builder on its
        related model and returns itself when that returns the builder.
        """
        cls, model = rt
        builder = self._qualified(ELOQUENT_BUILDER)
        # A SoftDeletes macro may target an unindexed SoftDeletingScope and still
        # say what it returns.
        if kind == 'model':
            to, res = self.call_target((builder, cls), method)
            return (to, res) if self._symbol(to) is not None or res is not None else None
        if kind == 'builder' and model:
            scope = self._symbol(self.resolve_method_in_hierarchy(
                model, 'scope' + method[:1].upper() + method[1:]))
            if scope is not None:
                return scope, rt
            macro = SOFT_DELETE_MACROS.get(method.lower())
            if macro is not None and self._uses_trait(model, SOFT_DELETES_TRAIT):
                to = f"{SOFT_DELETING_SCOPE}::add{macro}"
                return (self._symbol(to) or to,
                        rt if method.lower() in SOFT_DELETE_BUILDER_MACROS else None)
            return None
        if kind == 'relation':
            to, res = self.call_target((builder, model), method)
            if self._symbol(to) is None and res is None:
                return None
            if res is not None and self.eloquent_kind(res[0]) == 'builder':
                res = rt
            return to, res
        return None

    def add_relationship(self, from_fqn: str, to_fqn: str, edge_type: str):
        self._eloquent_kinds.clear()
        self._containers.clear()
        self._trait_users = None
        if edge_type == 'EXTENDS':
            self.parents.setdefault(from_fqn, []).append(to_fqn)
        elif edge_type == 'USES_TRAIT':
            self.traits.setdefault(from_fqn, []).append(to_fqn)
        elif edge_type == 'IMPLEMENTS':
            self.interfaces.setdefault(from_fqn, []).append(to_fqn)

    def resolve_class_name(self, raw_name: str, current_ns: str, aliases: Dict[str, str]) -> str:
        """
        Resolves class name against aliases, namespace, and symbol table. A
        global-namespace name that is not an indexed class may be a Laravel class
        alias (`use DB;`, `Route::get()` in routes/*.php): those are registered
        for exactly that global name, so a namespaced miss is left alone.
        """
        name = self._resolve_class_name(raw_name, current_ns, aliases)
        if self.class_aliases and '\\' not in name and name not in self.class_fqns:
            target = self.class_aliases.get(name.lower())
            if target is not None:
                return self._class(target) or target
        return name

    def _resolve_class_name(self, raw_name: str, current_ns: str, aliases: Dict[str, str]) -> str:
        if not raw_name:
            return ''
        if raw_name.startswith('\\'):
            name = raw_name.lstrip('\\')
            return self._class(name) or name

        # 1. Alias match (case-insensitive, like PHP)
        aliased = self._alias(aliases, raw_name)
        if aliased is not None:
            return self._class(aliased) or aliased

        # 2. Sub-namespace alias match (e.g. Sub\Class where Sub is imported)
        if '\\' in raw_name:
            first_seg = raw_name.split('\\')[0]
            prefix = self._alias(aliases, first_seg)
            if prefix is not None:
                name = f"{prefix}\\{raw_name[len(first_seg)+1:]}"
                return self._class(name) or name

        # 3. Current namespace
        if current_ns:
            candidate = f"{current_ns}\\{raw_name}"
            if candidate in self.class_fqns:
                return candidate
            if raw_name in self.class_fqns:
                return raw_name
            return self._class(candidate) or self._class(raw_name) or candidate

        return self._class(raw_name) or raw_name

    def _view_files(self, name: str, root: str) -> List[str]:
        """`file:` candidates for view `name` (`a.b`, `ns::a.b`), in Laravel's lookup order."""
        ns, sep, rest = name.partition('::')
        if not sep:
            ns, rest = '', name
        rel = rest.replace('.', '/')
        if ns:
            # `resources/views/vendor/<ns>` overrides a package's own views.
            dirs = [posixpath.join(root, 'resources/views/vendor', ns)] \
                + self.view_namespaces.get(ns, [])
        else:
            dirs = [posixpath.join(root, 'resources/views')]
        return ['file:' + posixpath.join(d, rel + ext) for d in dirs for ext in VIEW_EXTENSIONS]

    def _component_candidates(self, name: str, root: str) -> List[Tuple[str, str]]:
        """('class', FQN) / ('file', `file:` FQN) candidates for `<x-name>`, in Laravel's order."""
        prefix, sep, rest = name.partition('::')
        if not sep:
            prefix, rest = '', name
        segs = [x for x in rest.split('.') if x]
        if not segs:
            return []
        studly = '\\'.join(_studly(x) for x in segs)
        out: List[Tuple[str, str]] = []
        if prefix:
            if prefix in self.blade_ns:
                out.append(('class', self.blade_ns[prefix] + '\\' + studly))
            dirs = list(self.blade_anon.get(prefix, []))
            # A package's `ns::components.name` view.
            dirs += [posixpath.join(d, 'components') for d in self.view_namespaces.get(prefix, [])]
            dirs.append(posixpath.join(root, 'resources/views/vendor', prefix, 'components'))
            if prefix == 'mail':
                dirs += [posixpath.join(root, d) for d in MAIL_COMPONENT_DIRS]
        else:
            if rest in self.blade_alias:
                out.append(('class', self.blade_alias[rest]))
            out.append(('class', APP_COMPONENT_NS + studly))
            out.append(('class', APP_COMPONENT_NS + studly + '\\' + _studly(segs[-1])))
            dirs = [posixpath.join(root, 'resources/views/components')] \
                + self.blade_anon.get('', [])
        rel = '/'.join(segs)
        for d in dirs:
            for tail in (rel + BLADE_SUFFIX, rel + '/index' + BLADE_SUFFIX,
                         rel + '/' + segs[-1] + BLADE_SUFFIX):
                out.append(('file', 'file:' + posixpath.join(d, tail)))
        return out

    def _route_name_edge(self, raw: RawEdge) -> Optional[Edge]:
        """
        `route('posts.show')` -> the `route:` symbol of that name. A name no indexed
        route has (a `vendor/` package route) is an external `route:<name>` edge --
        unless nothing here is Laravel, or the project declares its own `route()`.
        """
        if raw.via_method != 'method' and f"global\\{raw.via_method}" in self.custom_helpers:
            return None
        name = raw.method_name or ''
        to_fqn = self.route_names.get(name)
        if to_fqn is None:
            if not self.laravel and not self.route_names:
                return None
            to_fqn = f"route:{name}"
        return Edge(
            id=None,
            from_fqn=raw.from_fqn,
            to_fqn=to_fqn,
            edge_type='ROUTE',
            raw_expression=raw.raw_expression,
            file=raw.file,
            line=raw.line
        )

    def _view_edge(self, raw: RawEdge) -> Optional[Edge]:
        """
        A view reference -> the first candidate that is indexed: a view file
        (INCLUDES) or, for `<x-name>`, a component class (CALLS its constructor,
        else `render`). Nothing indexed: the first file candidate, flagged external
        -- unless this is not a Laravel project at all (its own `->view('x')`), where
        the edge is dropped. A namespace nothing registers has no candidate: no target.
        """
        root = raw.via_method or ''
        if raw.method_name == 'livewire':
            return self._livewire_mount_edge(raw)
        cands: List[Tuple[str, str]] = []
        for name in raw.receiver or ():
            if raw.method_name == 'component':
                cands.extend(self._component_candidates(name, root))
            else:
                cands.extend(('file', f) for f in self._view_files(name, root))
        to_fqn: Optional[str] = None
        edge_type = 'INCLUDES'
        for kind, fqn in cands:
            if kind == 'file':
                if fqn in self.symbol_fqns:
                    to_fqn = fqn
                    break
                continue
            cls = self._class(fqn)
            if cls is None:
                continue
            edge_type = 'CALLS'
            to_fqn = next((t for t in (self.resolve_method_in_hierarchy(cls, '__construct'),
                                       self.resolve_method_in_hierarchy(cls, 'render'))
                           if self._symbol(t) is not None), cls)
            break
        if to_fqn is None:
            files = [f for k, f in cands if k == 'file']
            if files and not self.laravel:
                return None
            to_fqn = files[0] if files else None
        return Edge(
            id=None,
            from_fqn=raw.from_fqn,
            to_fqn=to_fqn,
            edge_type=edge_type,
            raw_expression=raw.raw_expression,
            file=raw.file,
            line=raw.line
        )

    def _livewire_mount_edge(self, raw: RawEdge) -> Optional[Edge]:
        """
        `<livewire:cart.cart-panel>` / `@livewire('cart.cart-panel')` -> the component
        class (2.x or 3.x namespace, `Name\\Index` too): CALLS its `mount()`, else
        `render()`, else the class. Not indexed: an external edge to the class in the
        namespace the project uses; dropped outside a Laravel project.
        """
        names = list(raw.receiver or ())
        segs = [x for x in (names[0].split('.') if names else []) if x]
        if not segs:
            return None
        studly = '\\'.join(_studly(x) for x in segs)
        namespaces = list(LIVEWIRE_NAMESPACES)
        if not any(c.startswith(namespaces[0]) for c in self.class_fqns):
            namespaces.reverse()
        cands = [ns + studly + tail for ns in namespaces for tail in ('', '\\Index')]
        to_fqn: Optional[str] = None
        for cand in cands:
            cls = self._class(cand)
            if cls is not None:
                to_fqn = next((t for t in (self.resolve_method_in_hierarchy(cls, 'mount'),
                                           self.resolve_method_in_hierarchy(cls, 'render'))
                               if self._symbol(t) is not None), cls)
                break
        if to_fqn is None:
            if not self.laravel and not self.livewire_views():
                return None
            to_fqn = cands[0]
        return Edge(id=None, from_fqn=raw.from_fqn, to_fqn=to_fqn, edge_type='CALLS',
                    raw_expression=raw.raw_expression, file=raw.file, line=raw.line)

    def resolve_method_in_hierarchy(self, class_fqn: str, method_name: str) -> str:
        """Finds declaring class/trait of a method in class hierarchy."""
        direct = f"{class_fqn}::{method_name}"
        hit = self._symbol(direct)
        if hit is not None:
            return hit

        visited = {class_fqn}
        queue = [class_fqn]

        while queue:
            curr = queue.pop(0)
            # Check traits of curr
            for trait in self.traits.get(curr, []):
                if trait not in visited:
                    visited.add(trait)
                    hit = self._symbol(f"{trait}::{method_name}")
                    if hit is not None:
                        return hit
                    queue.append(trait)

            # Check parents of curr
            for parent in self.parents.get(curr, []):
                if parent not in visited:
                    visited.add(parent)
                    hit = self._symbol(f"{parent}::{method_name}")
                    if hit is not None:
                        return hit
                    queue.append(parent)

        # Fallback to direct name on target class
        return direct

    def trait_users(self, trait: str) -> List[str]:
        """
        Indexed classes (not traits or interfaces) that `trait` is mixed into:
        through `use`, a trait that uses it, or an ancestor that does. Sorted.
        """
        if self._trait_users is None:
            users: Dict[str, Set[str]] = {}
            children: Dict[str, List[str]] = {}
            for cls, parents in self.parents.items():
                for parent in parents:
                    children.setdefault(parent, []).append(cls)
            for cls in sorted(self.class_fqns - self.trait_fqns - self.interface_fqns):
                if cls not in self.traits:
                    continue
                visited: Set[str] = set()
                stack = list(self.traits[cls])
                while stack:
                    t = stack.pop()
                    if t in visited:
                        continue
                    visited.add(t)
                    stack.extend(self.traits.get(t, ()))
                below = [cls]
                seen = {cls}
                while below:
                    c = below.pop()
                    for t in visited:
                        users.setdefault(t, set()).add(c)
                    for child in children.get(c, ()):
                        if child not in seen and child not in self.trait_fqns:
                            seen.add(child)
                            below.append(child)
            self._trait_users = {t: sorted(cs) for t, cs in users.items()}
        return self._trait_users.get(trait, [])

    def trait_prop_call(self, raw: RawEdge) -> Optional[str]:
        """
        `$this->prop->m()` in a trait that does not type `$prop` itself: the
        method every class mixing the trait in resolves it to, when they agree.
        A class whose own resolution fails is tolerated only when a subclass
        stands in for it (an abstract base leaving the property to its children);
        any leaf without a type gives None, while a user typing it by a class that
        does not exist (see _dangling_class) is left out. Users that disagree (a subclass
        overriding the method) get the method of the nearest indexed type all
        their property types share, as a property declared with that base type
        would; none sharing one that has the method gives None.
        """
        users = self.trait_users(raw.current_class or '')
        if not users or len(users) > TRAIT_USERS_LIMIT:
            return None
        has_child = {p for c in users for p in self.parents.get(c, ())}
        method = raw.method_name or ''
        targets: Set[str] = set()
        receivers: List[str] = []
        for cls in users:
            rt = self.receiver_type(
                ('prop', ('class', '\\' + cls), raw.prop_name or '', None), raw)
            to = self.call_target(rt, method)[0] \
                if rt and rt[0] and rt[0] != ARRAY_OF else None
            if to is not None and self._symbol(to) is None and (
                    to.rpartition('::')[0] in self.class_fqns and to not in self.magic_fqns):
                to = None
            if to is None:
                if cls in has_child:
                    continue
                return None
            if self._dangling_class(rt[0]):
                continue
            targets.add(to)
            receivers.append(rt[0])
        if len(targets) <= 1:
            return next(iter(targets), None)
        return self._common_base_call(receivers, method)

    def _dangling_class(self, cls: str) -> bool:
        """
        `cls` is not indexed although other classes of its namespace are: a
        reference to a class the project does not have (deleted, never written),
        not an external one.
        """
        if self._class(cls) is not None:
            return False
        if self._namespaces is None:
            self._namespaces = {c.rpartition('\\')[0].lower() for c in self.class_fqns}
        ns = cls.lstrip('\\').rpartition('\\')[0].lower()
        return bool(ns) and ns in self._namespaces

    def _common_base_call(self, classes: List[str], method: str) -> Optional[str]:
        """
        `method` on the nearest indexed class or interface every one of `classes`
        is or descends from (breadth-first from the first), when it has an indexed
        `method`; None otherwise.
        """
        shared: Optional[Set[str]] = None
        for cls in dict.fromkeys(classes):
            line = {cls} | {anc for anc, _ in self._ancestry(cls)}
            shared = line if shared is None else shared & line
        for cand in [classes[0]] + [anc for anc, _ in self._ancestry(classes[0])]:
            if shared is None or cand not in shared or cand in self.trait_fqns \
                    or self._class(cand) is None:
                continue
            to = self.call_target((cand, None), method)[0]
            return to if self._symbol(to) is not None else None
        return None

    def prop_type_in_hierarchy(self, class_fqn: str, prop: str) -> Optional[str]:
        """Declared type of `$prop` on the class, its traits or its ancestors."""
        visited = {class_fqn}
        queue = [class_fqn]
        while queue:
            curr = queue.pop(0)
            hit = self.prop_types.get(f"{curr}::{prop}")
            if hit is not None:
                return hit
            for nxt in self.traits.get(curr, []) + self.parents.get(curr, []):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        return None

    def forward_static_call(self, class_fqn: str, method_name: str,
                            _seen: Optional[Set[str]] = None) -> Optional[str]:
        """
        `Log::error()` on a class that does not declare `error` -> the indexed
        method on a class it forwards to (a facade's targets, `@mixin`, declared
        on it or an ancestor), or None. Targets are tried in order and followed
        on: `DB::raw()` -> DatabaseManager (`@see`) -> Connection (its `@mixin`).
        """
        seen = _seen if _seen is not None else {class_fqn}
        targets: List[str] = []
        visited = {class_fqn}
        queue = [class_fqn]
        while queue:
            curr = queue.pop(0)
            targets.extend(self.forwards.get(curr, ()))
            for nxt in self.traits.get(curr, []) + self.parents.get(curr, []):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        for target in targets:
            if target.startswith('\\'):
                name = target.lstrip('\\')
                cls = self._class(name) or name
            else:
                # A facade's container key (`'log'`).
                cls = self.container_key_class(target)
                if cls is None:
                    continue
            if cls in seen:
                continue
            seen.add(cls)
            hit = self._symbol(self.resolve_method_in_hierarchy(cls, method_name)) \
                or self._dynamic_where(cls, method_name)
            if hit is None:
                hit = self.forward_static_call(cls, method_name, seen)
            if hit is not None:
                return hit
        return None

    def _special_class(self, raw: RawEdge) -> Optional[str]:
        """`new self` / `new static` / `new parent` -- never a class literally named so."""
        name = (raw.scope_class or '').lower()
        if name in ('self', 'static'):
            return raw.current_class or None
        if name == 'parent' and raw.current_class:
            parents = self.parents.get(raw.current_class)
            return parents[0] if parents else None
        return None

    def resolve_function(self, fn_name: str, current_ns: str,
                         aliases: Dict[str, str]) -> Optional[str]:
        """
        FQN of a called function, following PHP's own lookup order, or None for
        a known built-in (dropped to keep the graph about project code).

        `\\foo()` is global; `Sub\\foo()` is relative to an imported or the
        current namespace; a bare `foo()` tries `<ns>\\foo` and then the global
        `foo` -- which is exactly where PHP falls back at runtime, so an
        unindexed bare call is recorded as `global\\foo`, not as a namespaced
        function that cannot exist. The old code also kept the leading backslash
        of `\\array_pop()` and produced `Ns\\\\array_pop`.
        """
        if not fn_name:
            return None
        if fn_name.startswith('\\'):
            name = fn_name.lstrip('\\')
            if '\\' in name:
                return self._symbol(name) or name
            return self._global_function(name)

        if '\\' in fn_name:
            first = fn_name.split('\\')[0]
            prefix = self._alias(aliases, first)
            rest = fn_name[len(first) + 1:]
            if prefix is not None:
                name = f"{prefix}\\{rest}"
            else:
                name = f"{current_ns}\\{fn_name}" if current_ns else fn_name
            return self._symbol(name) or name

        aliased = self._alias(aliases, f"func:{fn_name}")
        if aliased is not None:
            # `use function sprintf;` imports a global function.
            if '\\' not in aliased:
                return self._global_function(aliased)
            return self._symbol(aliased) or aliased
        if current_ns:
            hit = self._symbol(f"{current_ns}\\{fn_name}")
            if hit is not None:
                return hit
        if fn_name in self.symbol_fqns:
            return fn_name
        return self._global_function(fn_name)

    def _global_function(self, name: str) -> Optional[str]:
        """
        A call that lands in the global namespace. A built-in wins over any
        indexed declaration of the same name: those exist only as polyfills
        (`symfony/polyfill-mbstring` defines `mb_substr` under a
        function_exists guard), and the real call goes to the built-in.
        Attributing it to the polyfill gave one vendor file ~2,000 phantom
        callers in one project once guarded functions were indexed.
        """
        if name.lower() in PHP_BUILTIN_FUNCTIONS:
            return None
        return self._symbol(f"global\\{name}") or f"global\\{name}"

    def _unknown_element_prior(self, raw: RawEdge) -> Optional[Tuple]:
        """
        The fallback of a variable receiver typed by a collection element
        ('elem'/'chunk' with a prior, or an 'or') when the element is not known.
        """
        rec = raw.receiver
        if rec and rec[0] == 'with_elem':
            # An element tag says nothing about the variable itself: what it was.
            return rec[1] or ('of', None, rec[2])
        if not rec or len(rec) < 3 or not rec[2]:
            return None
        if rec[0] in ('elem', 'chunk'):
            primary = self.receiver_type(rec[:2], raw)
        elif rec[0] == 'or':
            primary = self.receiver_type(rec[1], raw)
        else:
            return None
        return rec[2] if primary is None else None

    def resolve_edge(self, raw: RawEdge) -> Optional[Edge]:
        """Resolves a RawEdge into a concrete Edge."""
        edge_type = raw.edge_type
        to_fqn = None
        current_ns = raw.current_ns or ''
        aliases = raw.file_aliases or {}

        if raw.kind == 'dynamic':
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=None,
                edge_type='DYNAMIC_UNRESOLVED',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line,
                callee_name=raw.method_name.lower() if raw.method_name else None
            )

        elif raw.kind in ('extends', 'implements', 'uses_trait'):
            resolved_cls = self.resolve_class_name(raw.scope_class or '', current_ns, aliases)
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=resolved_cls,
                edge_type=edge_type,
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'this_method':
            if raw.current_class:
                to_fqn = self.call_target((raw.current_class, None), raw.method_name or '')[0]
            elif is_blade(raw.file):
                # `$this->m()` / `wire:click="m"` in a view: the Livewire component's.
                cls = self.livewire_component(raw.file)
                if cls is None:
                    return Edge(id=None, from_fqn=raw.from_fqn, to_fqn=None,
                                edge_type='DYNAMIC_UNRESOLVED', raw_expression=raw.raw_expression,
                                file=raw.file, line=raw.line,
                                callee_name=(raw.method_name or '').lower() or None)
                to_fqn = self.call_target((cls, None), raw.method_name or '')[0]
            else:
                to_fqn = f"$this::{raw.method_name}"
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'self_static':
            if raw.current_class:
                to_fqn = self.call_target((raw.current_class, None), raw.method_name or '')[0]
            else:
                to_fqn = f"self::{raw.method_name}"
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'parent':
            parent_cls = None
            if raw.current_class and raw.current_class in self.parents:
                parents = self.parents[raw.current_class]
                if parents:
                    parent_cls = parents[0]
            if parent_cls:
                to_fqn = self.resolve_method_in_hierarchy(parent_cls, raw.method_name or '')
            else:
                to_fqn = f"parent::{raw.method_name}"
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'scoped_class':
            target_cls = self.resolve_class_name(raw.scope_class or '', current_ns, aliases)
            to_fqn = self.call_target((target_cls, None), raw.method_name or '')[0]
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'route':
            target_cls = self.resolve_class_name('\\' + (raw.scope_class or ''), '', {})
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=self.call_target((target_cls, None), raw.method_name or '')[0],
                edge_type='ROUTE',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'view':
            return self._view_edge(raw)

        elif raw.kind == 'route_name':
            return self._route_name_edge(raw)

        elif raw.kind == 'include':
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=raw.scope_class,
                edge_type='INCLUDES',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'ability':
            to_fqn = self.ability_target(raw)
            if to_fqn is None:
                return None
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'dispatch':
            return None     # one edge per listener: resolve_edges calls dispatch_edges

        elif raw.kind in ('relation_prop', 'relation_name'):
            to_fqn = self.relation_property_target(raw) if raw.kind == 'relation_prop' \
                else self.relation_name_target(raw)
            if to_fqn is None:
                return None     # a plain attribute read, or a string naming no relation
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'chain':
            prior = self._unknown_element_prior(raw)
            if prior is not None:
                # `$row->m()` whose element is unknown: the edge cgm made before elements were typed.
                if prior[0] == 'class':
                    return self.resolve_edge(replace(raw, kind='local_var', scope_class=prior[1],
                                                     receiver=None))
                if prior[0] == 'container':
                    return self.resolve_edge(replace(raw, kind='container', scope_class=prior[1],
                                                     via_method=prior[2], receiver=None))
                return self.resolve_edge(replace(raw, receiver=prior))
            rt = self.receiver_type(raw.receiver, raw)
            to_fqn = self.call_target(rt, raw.method_name or '')[0] \
                if rt and rt[0] and rt[0] != ARRAY_OF else None
            if to_fqn is None or (self._symbol(to_fqn) is None
                                  and to_fqn.rpartition('::')[0] in self.class_fqns
                                  and to_fqn not in self.magic_fqns):
                # No declared type somewhere along the way -- or one too general: an
                # indexed class without the method (`getInstance(): Base` returning
                # `new static`). Stay honest rather than guess.
                return Edge(
                    id=None,
                    from_fqn=raw.from_fqn,
                    to_fqn=None,
                    edge_type='DYNAMIC_UNRESOLVED',
                    raw_expression=raw.raw_expression,
                    file=raw.file,
                    line=raw.line,
                    callee_name=raw.method_name.lower() if raw.method_name else None
                )
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'container':
            target_cls = self.container_target(raw)
            if not target_cls:
                return Edge(
                    id=None,
                    from_fqn=raw.from_fqn,
                    to_fqn=None,
                    edge_type='DYNAMIC_UNRESOLVED',
                    raw_expression=raw.raw_expression,
                    file=raw.file,
                    line=raw.line,
                    callee_name=raw.method_name.lower() if raw.method_name else None
                )
            to_fqn = self.call_target((target_cls, None), raw.method_name or '')[0]
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'this_prop':
            rt = self.receiver_type(
                ('prop', ('class', '\\' + (raw.current_class or '')), raw.prop_name or '',
                 raw.scope_class), raw) if raw.current_class and raw.prop_name else None
            if rt is not None and rt[0] == ARRAY_OF:
                rt = None   # `@var Foo[]`: an array has no methods
            if (rt is None or not rt[0]) and raw.current_class in self.trait_fqns:
                to_fqn = self.trait_prop_call(raw)
                if to_fqn is not None:
                    return Edge(
                        id=None,
                        from_fqn=raw.from_fqn,
                        to_fqn=to_fqn,
                        edge_type='CALLS',
                        raw_expression=raw.raw_expression,
                        file=raw.file,
                        line=raw.line
                    )
            if rt is None or not rt[0]:
                # Untyped property: the same unresolved edge as before typing existed.
                return Edge(
                    id=None,
                    from_fqn=raw.from_fqn,
                    to_fqn=None,
                    edge_type='DYNAMIC_UNRESOLVED',
                    raw_expression=raw.raw_expression,
                    file=raw.file,
                    line=raw.line,
                    callee_name=raw.method_name.lower() if raw.method_name else None
                )
            to_fqn = self.call_target(rt, raw.method_name or '')[0]
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind in ('param_var', 'local_var'):
            target_cls = self.resolve_class_name(raw.scope_class or '', current_ns, aliases)
            to_fqn = self.call_target((target_cls, None), raw.method_name or '')[0]
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'new':
            target_cls = self._special_class(raw) or self.resolve_class_name(
                raw.scope_class or '', current_ns, aliases)
            to_fqn = self.resolve_method_in_hierarchy(target_cls, '__construct')
            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        elif raw.kind == 'function':
            to_fqn = self.resolve_function(raw.method_name or '', current_ns, aliases)
            if to_fqn is None:
                return None

            return Edge(
                id=None,
                from_fqn=raw.from_fqn,
                to_fqn=to_fqn,
                edge_type='CALLS',
                raw_expression=raw.raw_expression,
                file=raw.file,
                line=raw.line
            )

        return None


# Lower-cased short name of a method FQN (`App\\Foo::Bar` -> `bar`). Queries must
# use this exact expression for SQLite to pick idx_symbols_method_name.
METHOD_NAME_SQL = "lower(substr(fqn, instr(fqn, '::') + 2))"

# Schema features an index must have for the current code to use it fully.
# An index built by an older cgm still answers queries; it just cannot list
# possible callers, and --incremental falls back to a full rebuild once.
SCHEMA_EDGE_COLUMNS = ('callee_name',)
# Bumped whenever stored values change meaning without a schema change -- a new
# `bindings` kind, a richer stored type, newly parsed files -- so --incremental
# rebuilds once on its own instead of mixing old and new rows. (2: method return
# types fully qualified, `static`, docblock `@return`, relation models. 3: every
# change through every feature -- Blade, JS/TS/Vue, Nuxt, HTTP and form-event bindings --
# which shipped without a bump.)
INDEX_FORMAT = '3'


def init_database(db_path: str, with_indexes: bool = True):
    """Initializes SQLite schema."""
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    cur.execute("DROP TABLE IF EXISTS symbols;")
    cur.execute("DROP TABLE IF EXISTS edges;")
    cur.execute("DROP TABLE IF EXISTS meta;")
    cur.execute("DROP TABLE IF EXISTS files;")
    cur.execute("DROP TABLE IF EXISTS bindings;")

    cur.execute("""
    CREATE TABLE symbols (
        id INTEGER PRIMARY KEY,
        fqn TEXT NOT NULL,
        type TEXT NOT NULL,        -- class | interface | trait | enum | method | function
                                   -- | property | constant | enum_case | file | route
        file TEXT NOT NULL,
        line_start INTEGER,
        line_end INTEGER,
        signature TEXT,
        docblock TEXT,
        visibility TEXT,           -- public | protected | private | null for free functions
        is_static INTEGER DEFAULT 0,
        is_abstract INTEGER DEFAULT 0,
        parent_class TEXT,         -- FQN of containing class, null for top-level
        file_hash TEXT,            -- sha256 of the source file; verified on read, drives incremental index
        indexed_at TEXT,
        return_type TEXT           -- declared return type, used to type receivers in pass 2
    );
    """)

    cur.execute("""
    CREATE TABLE edges (
        id INTEGER PRIMARY KEY,
        from_fqn TEXT NOT NULL,
        to_fqn TEXT,                -- null when unresolved
        edge_type TEXT NOT NULL,    -- CALLS | EXTENDS | IMPLEMENTS | USES_TRAIT | INCLUDES | ROUTE | DYNAMIC_UNRESOLVED
        raw_expression TEXT,        -- original source snippet, useful when to_fqn is null
        file TEXT,
        line INTEGER,
        is_external INTEGER DEFAULT 0, -- to_fqn resolved, but no such symbol is indexed
        callee_name TEXT            -- lower-cased method name of an unresolved call
    );
    """)

    cur.execute("""
    CREATE TABLE meta (
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """)

    # Every scanned file, including those that declare no symbols. Incremental
    # indexing keys off this: deriving hashes from the symbols table alone
    # treated symbol-free files as new on every run.
    cur.execute("""
    CREATE TABLE files (
        file TEXT PRIMARY KEY,
        file_hash TEXT NOT NULL,
        has_error INTEGER DEFAULT 0,
        indexed_at TEXT,
        size INTEGER,               -- with mtime_ns: lets --incremental skip hashing
        mtime_ns INTEGER            -- files that were not touched
    );
    """)

    # Laravel container bindings and global class aliases, read from the
    # indexed code (service providers, Application, Facade, config/app.php).
    # Pass 2 needs every file's rows, so --incremental reloads them.
    cur.execute("""
    CREATE TABLE bindings (
        abstract TEXT NOT NULL,     -- container key, class/contract FQN, or alias name
        concrete TEXT NOT NULL,     -- FQN of the class it resolves to
        kind TEXT NOT NULL,         -- key | class | alias
        file TEXT NOT NULL,
        line INTEGER
    );
    """)

    if with_indexes:
        create_indexes(cur)

    conn.commit()
    conn.close()


def create_indexes(cur: sqlite3.Cursor) -> None:
    """
    Secondary indexes. A full index creates them after the bulk insert -- one
    sorted build per index is cheaper than maintaining all eight row by row.
    """
    cur.execute("CREATE INDEX IF NOT EXISTS idx_symbols_fqn ON symbols(fqn);")
    # query_find filters on parent_class to list a class's members.
    cur.execute("CREATE INDEX IF NOT EXISTS idx_symbols_parent ON symbols(parent_class);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_edges_from ON edges(from_fqn);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_edges_to ON edges(to_fqn);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_edges_file ON edges(file);")
    # Possible callers: unresolved calls by method name, and how many classes
    # declare a method of that name. Both partial, so they cost little.
    cur.execute("CREATE INDEX IF NOT EXISTS idx_edges_callee ON edges(callee_name) "
                "WHERE callee_name IS NOT NULL;")
    cur.execute(f"CREATE INDEX IF NOT EXISTS idx_symbols_method_name ON symbols({METHOD_NAME_SQL}) "
                "WHERE type = 'method';")


def analyze(cur: sqlite3.Cursor) -> None:
    """
    Planner statistics. A full ANALYZE spent 2.4 s of a large index's persist phase on
    the expression index alone; a sampled one gives the planner the same
    choices -- every query here has one obviously right index.
    """
    cur.execute("PRAGMA analysis_limit = 1000;")
    cur.execute("ANALYZE;")


# ==============================================================================
# Local Registry and Path Management
# ==============================================================================

# A project name becomes a filename under ~/.cgm/dbs/, so it must not be able to
# escape it. Without this, `index "../../tmp/x" .` writes outside the store and
# `remove` would then delete that arbitrary path.
# Leading '.' is what needs blocking (it admits '..' and hidden files); '_' is
# harmless and commonly used as a scratch-project prefix.
PROJECT_NAME_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$')


def validate_project_name(name: str) -> Optional[str]:
    """Returns an error message if the name is unsafe as a filename, else None."""
    if not name:
        return "Project name must not be empty."
    if not PROJECT_NAME_RE.match(name):
        return (
            f"Invalid project name '{name}'. Use 1-64 characters from "
            "A-Z a-z 0-9 . _ - and do not start with a dot."
        )
    return None


@contextlib.contextmanager
def registry_lock():
    """
    Serialises every load -> modify -> save of registry.json. The project lock
    is per project, so two projects finishing at the same instant each loaded
    the registry, added themselves and saved: one entry was lost. Blocking;
    the critical section is milliseconds.
    """
    ensure_cgm_dirs()
    if fcntl is None:
        yield
        return
    with open(os.path.join(CGM_DIR, "registry.lock"), "w") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def project_index_lock(project_name: str):
    """
    Serialises indexing of one project.

    Two concurrent `index` runs share a database path, and init_database drops
    the tables while the other run is inserting into them. Locks are advisory
    and POSIX-only; where flock is unavailable the guard degrades to a no-op
    rather than refusing to run.
    """
    ensure_cgm_dirs()
    if fcntl is None:
        yield
        return

    lock_path = os.path.join(CGM_DIR, f"{project_name}.lock")
    handle = open(lock_path, "w")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise CgmLockedError(
                f"project '{project_name}' is already being indexed by another "
                f"process (lock: {lock_path}).")
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def ensure_cgm_dirs() -> None:
    """
    Ensures ~/.cgm and ~/.cgm/dbs exist and are private (0700): the indexes
    hold docblocks and raw expressions of private source code, and were
    world-readable under the default umask.
    """
    os.makedirs(CGM_DBS_DIR, mode=0o700, exist_ok=True)
    for path in (CGM_DIR, CGM_DBS_DIR):
        try:
            if os.stat(path).st_mode & 0o077:
                os.chmod(path, 0o700)
        except OSError:
            pass


def load_registry() -> Dict[str, dict]:
    """
    Loads ~/.cgm/registry.json, creating parent directory if missing.

    An unreadable registry is preserved, not discarded. Returning {} silently
    used to mean the next index would overwrite the damaged file and take every
    other project's registration with it -- the databases would survive in
    ~/.cgm/dbs/ but their root paths and metrics would be gone.
    """
    ensure_cgm_dirs()
    if not os.path.exists(REGISTRY_PATH):
        return {}
    try:
        with open(REGISTRY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        backup = f"{REGISTRY_PATH}.corrupt.{int(time.time())}"
        try:
            os.replace(REGISTRY_PATH, backup)
            print(f"Warning: could not read registry ({e}).\n"
                  f"         Kept a copy at {backup}; starting from an empty registry.",
                  file=sys.stderr)
        except OSError:
            print(f"Warning: could not read registry ({e}).", file=sys.stderr)
        return {}

    if not isinstance(data, dict):
        print(f"Warning: registry at {REGISTRY_PATH} is not a JSON object; ignoring it.",
              file=sys.stderr)
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def save_registry(registry: Dict[str, dict]) -> None:
    """Atomically writes registry dictionary to ~/.cgm/registry.json."""
    ensure_cgm_dirs()
    tmp_path = os.path.join(CGM_DIR, f"registry.json.tmp.{os.getpid()}")
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(registry, f, indent=2)
            # os.replace makes the swap atomic, but only fsync makes the new
            # contents durable; without it a crash can leave a truncated file
            # under the final name.
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, REGISTRY_PATH)
    except Exception:
        # Never leave a half-written temp file behind on failure.
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def resolve_project_db(project_name: Optional[str] = None) -> Tuple[str, str]:
    """
    Resolves project name and database path from the registry.
    If project_name is None and exactly one project exists, defaults to that project.
    Otherwise, raises CgmError with an appropriate message.
    """
    registry = load_registry()
    if not registry:
        raise CgmError("No projects registered in CGM.\n"
                       "Run 'cgm.py index <project_name> <root_path>' first.")

    if project_name is None:
        if len(registry) == 1:
            project_name = next(iter(registry.keys()))
        else:
            projects_list = ", ".join(sorted(registry.keys()))
            raise CgmError(f"Multiple projects registered ({projects_list}).\n"
                           "Please specify one with --project <name>.")

    if project_name not in registry:
        projects_list = ", ".join(sorted(registry.keys()))
        raise CgmError(f"Project '{project_name}' not found in registry.\n"
                       f"Registered projects: {projects_list}")

    entry = registry[project_name]
    db_path = entry.get("db_path")
    if not db_path:
        db_path = os.path.join(CGM_DBS_DIR, f"{project_name}.sqlite")

    if not os.path.exists(db_path):
        raise CgmError(
            f"Database file '{db_path}' for project '{project_name}' does not exist.\n"
            f"Please run 'cgm.py index {project_name} <root_path>' first.")

    return project_name, db_path


# ==============================================================================
# Query Engine (Shared Logic)
#
# Every query function returns a structured dict. Text rendering for the CLI and
# the MCP tools lives in the format_* helpers below, so the web dashboard can
# consume structured rows directly instead of re-parsing pipe-delimited text.
# ==============================================================================

# Result caps. Without them a single broad query on a monolith can emit
# megabytes of text and blow up the context window of the calling agent.
DEFAULT_FIND_LIMIT = 100
DEFAULT_EDGE_LIMIT = 100

# Inheritance edges are queried by their own commands (`impl`, `uses`) so that
# they are discoverable; `callers` keeps returning every edge type, unchanged,
# because its output format is documented and parsed elsewhere.
RELATION_EDGE_TYPES = ('EXTENDS', 'IMPLEMENTS', 'USES_TRAIT')
MAX_LIMIT = 10000


# A raw expression is a verbatim source slice, so it can span many lines and run
# to tens of kilobytes (an inline SQL string, for instance: the largest seen
# is 22KB). Emitted as-is it breaks the
# one-edge-per-line output contract and defeats the row caps, since a single row
# can outweigh the whole page.
MAX_EXPRESSION_CHARS = 200

# Alternatives named in an ambiguity warning before it collapses to a count.
MAX_ALTERNATIVES_SHOWN = 5


def _compact_expression(expr: Optional[str], limit: int = MAX_EXPRESSION_CHARS) -> Optional[str]:
    """Collapses an expression to a single line and bounds its length."""
    if not expr:
        return expr
    flat = ' '.join(expr.split())
    if len(flat) > limit:
        return flat[:limit - 1] + '\u2026'
    return flat


def _clamp_limit(limit: Optional[int], default: int) -> int:
    if limit is None:
        return default
    if limit <= 0:
        return MAX_LIMIT
    return min(limit, MAX_LIMIT)


def get_connection(db_path: str, read_only: bool = True) -> Tuple[sqlite3.Connection, Optional[str]]:
    """Opens SQLite DB (read-only by default) and fetches indexed root path."""
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"Database file '{db_path}' not found. Run index first.")

    if read_only:
        if os.name == 'nt':
            from urllib.request import pathname2url
            url_path = pathname2url(db_path)
        else:
            # What pathname2url does on POSIX, without importing urllib.request
            # (~25 ms, a sixth of a query's wall time).
            url_path = urllib.parse.quote(db_path)
        uri = f"file:{url_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    else:
        conn = sqlite3.connect(db_path)

    cur = conn.cursor()
    root_path = None
    try:
        cur.execute("SELECT value FROM meta WHERE key = 'root_path';")
        row = cur.fetchone()
        if row:
            root_path = row[0]
    except Exception:
        pass
    return conn, root_path


def _candidate_rank(file_path: str, line_start: int, line_end: int) -> Tuple[int, int, int, int]:
    """
    Ranks duplicate FQN candidates so the most plausible real definition wins.

    Legacy monoliths routinely carry IDE stub files (e.g. '.ide_stubs.php')
    that redeclare every class with empty method bodies. Picking one of those by
    accident makes cgm confidently report that a method does nothing.
    Lower tuple sorts first.
    """
    base = os.path.basename(file_path)
    parts = file_path.replace('\\', '/').split('/')
    is_hidden = 1 if base.startswith('.') or any(p.startswith('.') for p in parts[:-1]) else 0
    is_vendor = 1 if any(p in ('vendor', 'node_modules') for p in parts) else 0
    is_test = 1 if any(p in ('test', 'tests', 'Test', 'Tests', 'stubs', 'fixtures') for p in parts) else 0
    span = (line_end or 0) - (line_start or 0)
    return (is_hidden, is_vendor, is_test, -span)


def _like_contains(text: str) -> str:
    """
    A `LIKE ? ESCAPE '\\'` pattern matching `text` literally anywhere. Unescaped,
    `_` and `%` in a query are wildcards: `find "get_"` matched every name with
    `get` plus any character (31k symbols on a large index instead of the snake_case few).
    """
    return f"%{_like_escape(text)}%"


def _like_escape(text: str) -> str:
    """`text` as a literal inside a `LIKE ... ESCAPE '\\'` pattern."""
    return text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def list_file_symbols(db_path: str, path: str, limit: Optional[int] = None,
                      offset: int = 0) -> Dict[str, Any]:
    """
    Lists every symbol declared in one file, in declaration order.

    "What is in this file" is a core question in a monolith, and it is exactly
    the query that avoids reading a 1,400-line file to find out. Matches the
    exact relative path first, then falls back to a substring match so a bare
    basename works.
    """
    eff_limit = _clamp_limit(limit, DEFAULT_FIND_LIMIT)
    off = max(0, offset)
    needle = path.strip().lstrip('./')

    conn, _ = get_connection(db_path)
    cur = conn.cursor()

    select_sql = """
    SELECT fqn, signature, file, line_start, line_end, type, visibility
    FROM symbols
    WHERE {match}
    ORDER BY line_start, fqn
    LIMIT ? OFFSET ?;
    """
    count_sql = "SELECT COUNT(*) FROM symbols WHERE {match};"

    match = "file = ?"
    cur.execute(select_sql.format(match=match), (needle, eff_limit, off))
    rows = cur.fetchall()

    if not rows and off == 0:
        # Exact path missed; accept a suffix or fragment (e.g. a basename).
        match = "file LIKE ? ESCAPE '\\'"
        needle = _like_contains(needle)
        cur.execute(select_sql.format(match=match), (needle, eff_limit, off))
        rows = cur.fetchall()

    symbols = [
        {
            "fqn": r[0],
            "signature": r[1] or "",
            "file": r[2],
            "line_start": r[3],
            "line_end": r[4],
            "type": r[5],
            "visibility": r[6],
            "location": f"{r[2]}:{r[3]}-{r[4]}",
        }
        for r in rows
    ]

    if rows and len(rows) < eff_limit:
        total = off + len(rows)
    elif not rows and off == 0:
        total = 0
    else:
        cur.execute(count_sql.format(match=match), (needle,))
        total = cur.fetchone()[0]
    conn.close()

    return {
        "path": path,
        "total": total,
        "offset": off,
        "limit": eff_limit,
        "returned": len(symbols),
        "truncated": (off + len(symbols)) < total,
        "symbols": symbols,
    }


def _canonical_fqn(cur: sqlite3.Cursor, fqn: str) -> Optional[str]:
    """
    Returns the FQN as actually spelled in the index, or None if unknown.

    PHP class and method names are case-insensitive, so a caller may supply a
    different casing than the source declares. Resolving the spelling here --
    against `symbols`, once -- lets every edge query stay on the exact,
    index-backed path. Matching `COLLATE NOCASE` directly against `edges` would
    scan the larger table and then sort the result.
    """
    cur.execute("SELECT 1 FROM symbols WHERE fqn = ? LIMIT 1;", (fqn,))
    if cur.fetchone() is not None:
        return fqn
    cur.execute("SELECT fqn FROM symbols WHERE fqn = ? COLLATE NOCASE LIMIT 1;", (fqn,))
    row = cur.fetchone()
    return row[0] if row else None


def _lookup_symbol_rows(cur: sqlite3.Cursor, fqn: str) -> List[tuple]:
    """Fetches every symbol row for an FQN, exact match first, then case-insensitive."""
    cur.execute("""
    SELECT fqn, file, line_start, line_end, file_hash, type, signature
    FROM symbols
    WHERE fqn = ?;
    """, (fqn,))
    rows = cur.fetchall()
    if not rows:
        cur.execute("""
        SELECT fqn, file, line_start, line_end, file_hash, type, signature
        FROM symbols
        WHERE fqn = ? COLLATE NOCASE;
        """, (fqn,))
        rows = cur.fetchall()
    return rows


SYMBOL_TYPES = (
    'class', 'interface', 'trait', 'enum', 'method', 'function',
    'property', 'constant', 'enum_case', 'file', 'route',
)


def find_symbols(db_path: str, query: str, limit: Optional[int] = None,
                 offset: int = 0, types: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    Finds symbols by exact or partial name; a class name also lists its members.
    `types` narrows to given symbol kinds -- 'Manager' can match thousands of symbols
    across classes, methods and properties, and a caller usually wants one.
    Returns {'query', 'total', 'offset', 'limit', 'truncated', 'symbols': [...]}.

    The match set is every symbol whose FQN or parent class contains the query.
    Exact hits come first -- the FQN itself, then that class's members, then
    symbols whose short name is the query (`X::q`, `Ns\\q`) -- and the rest by
    file and line, so `find "OrderService"` leads with the class rather than
    whatever file sorts first. One scan pages and counts (a window COUNT):
    a separate COUNT(*) repeated the unindexable LIKE scan.
    """
    eff_limit = _clamp_limit(limit, DEFAULT_FIND_LIMIT)
    conn, _ = get_connection(db_path)
    cur = conn.cursor()

    where = """
    WHERE (fqn = ?
       OR fqn LIKE ? ESCAPE '\\'
       OR parent_class = ?
       OR parent_class LIKE ? ESCAPE '\\')
    """
    pattern = _like_contains(query)
    params: Tuple[Any, ...] = (query, pattern, query, pattern)
    if types:
        where += f"      AND type IN ({','.join('?' * len(types))})\n"
        params = params + tuple(types)
    core = _like_escape(query)
    rank_params = (query, query, f"%::{core}", f"%\\\\{core}")

    off = max(0, offset)
    cur.execute(f"""
    SELECT fqn, signature, file, line_start, line_end, type, visibility, COUNT(*) OVER ()
    FROM symbols
    {where}
    ORDER BY CASE WHEN fqn = ? THEN 0
                  WHEN parent_class = ? THEN 1
                  WHEN fqn LIKE ? ESCAPE '\\' OR fqn LIKE ? ESCAPE '\\' THEN 2
                  ELSE 3 END,
             file, line_start
    LIMIT ? OFFSET ?;
    """, params + rank_params + (eff_limit, off))
    rows = cur.fetchall()

    symbols = [
        {
            "fqn": r[0],
            "signature": r[1] or "",
            "file": r[2],
            "line_start": r[3],
            "line_end": r[4],
            "type": r[5],
            "visibility": r[6],
            "location": f"{r[2]}:{r[3]}-{r[4]}",
        }
        for r in rows
    ]

    # An empty page past the start says nothing about the total, so count then --
    # otherwise `offset=999999` would report a total of 999999.
    if rows:
        total = rows[0][7]
    elif off == 0:
        total = 0
    else:
        cur.execute(f"SELECT COUNT(*) FROM symbols {where};", params)
        total = cur.fetchone()[0]
    conn.close()

    return {
        "query": query,
        "types": list(types) if types else [],
        "total": total,
        "offset": off,
        "limit": eff_limit,
        "returned": len(symbols),
        "truncated": (off + len(symbols)) < total,
        "symbols": symbols,
    }


def get_symbol_code(db_path: str, fqn: str, file: Optional[str] = None,
                    line_start: Optional[int] = None) -> Dict[str, Any]:
    """
    Returns the exact source lines for a symbol.

    Reports two conditions the previous implementation swallowed silently:
      * ambiguous  - the FQN is declared in more than one file (the chosen
                     candidate is ranked, the rest are listed)
      * stale      - the file on disk no longer matches the hash recorded at
                     index time, so the stored line range may point at
                     unrelated code

    `file`/`line_start` pin a specific declaration. A caller that already has a
    concrete row in hand (a dashboard search result, say) must get back that
    row, not whatever the ranking prefers.
    """
    conn, root_path = get_connection(db_path)
    cur = conn.cursor()
    rows = _lookup_symbol_rows(cur, fqn)
    conn.close()

    if not rows:
        raise ValueError(f"Symbol '{fqn}' not found.")

    ranked = sorted(rows, key=lambda r: _candidate_rank(r[1], r[2], r[3]))
    if file:
        pinned = [r for r in ranked if r[1] == file
                  and (line_start is None or r[2] == line_start)]
        if pinned:
            ranked = pinned + [r for r in ranked if r not in pinned]
    chosen = ranked[0]
    real_fqn, file_rel, lstart, lend, stored_hash, sym_type, signature = chosen

    target_file = file_rel
    if root_path and not os.path.isabs(file_rel):
        target_file = os.path.join(root_path, file_rel)

    if not os.path.exists(target_file):
        raise FileNotFoundError(f"Source file '{target_file}' not found on disk.")

    with open(target_file, 'rb') as fp:
        raw = fp.read()

    stale = False
    if stored_hash:
        stale = hashlib.sha256(raw).hexdigest() != stored_hash

    # Split on '\n' only, mirroring build_line_offsets, which counts byte 0x0A
    # and nothing else. str.splitlines() also breaks on form feed and the
    # Unicode separators (\x0b \x0c \x1c \x1d \x1e \x85 \u2028 \u2029), so a
    # source file containing any of those would shift every subsequent line
    # index and return the wrong region -- or nothing at all.
    text = raw.decode('utf-8', errors='replace')
    text_lines = [ln + '\n' for ln in text.split('\n')]
    if text_lines:
        text_lines[-1] = text_lines[-1][:-1]  # last fragment has no trailing newline
    code = ''.join(text_lines[lstart - 1:lend])

    alternatives = [
        {
            "fqn": r[0],
            "file": r[1],
            "line_start": r[2],
            "line_end": r[3],
            "location": f"{r[1]}:{r[2]}-{r[3]}",
        }
        for r in ranked[1:]
    ]

    return {
        "fqn": real_fqn,
        "type": sym_type,
        "signature": signature or "",
        "file": file_rel,
        "line_start": lstart,
        "line_end": lend,
        "code": code,
        "stale": stale,
        "ambiguous": len(ranked) > 1,
        "alternatives": alternatives,
    }


def _query_edges(db_path: str, fqn: str, direction: str, limit: Optional[int],
                 offset: int, edge_types: Optional[Tuple[str, ...]] = None) -> Dict[str, Any]:
    """
    Shared paging logic for callers (direction='to') and callees ('from').

    Ordered to do the least work: page first, count only if the page came back
    full, and group only if the result is actually truncated. The previous
    version always ran three queries -- COUNT, SELECT and GROUP BY -- so a leaf
    method with no callers still cost three passes over the edge table.
    """
    eff_limit = _clamp_limit(limit, DEFAULT_EDGE_LIMIT)
    off = max(0, offset)
    col = 'to_fqn' if direction == 'to' else 'from_fqn'
    order = "file, line, from_fqn" if direction == 'to' else "line, id"
    peer_col = 'from_fqn' if direction == 'to' else 'to_fqn'

    type_clause = ''
    type_params: Tuple[Any, ...] = ()
    if edge_types:
        type_clause = f" AND edge_type IN ({','.join('?' * len(edge_types))})"
        type_params = tuple(edge_types)

    conn, _ = get_connection(db_path)
    cur = conn.cursor()

    select_sql = """
    SELECT from_fqn, to_fqn, raw_expression, file, line, edge_type, is_external
    FROM edges
    WHERE {match}
    ORDER BY {order}
    LIMIT ? OFFSET ?;
    """

    match = f"{col} = ?{type_clause}"
    cur.execute(select_sql.format(match=match, order=order),
                (fqn,) + type_params + (eff_limit, off))
    rows = cur.fetchall()

    # Nothing found: the caller may simply have used different casing. Resolve
    # the spelling against `symbols` and retry on the exact, indexed path --
    # never with `COLLATE NOCASE` against `edges`, which scans and then sorts.
    if not rows and off == 0:
        canonical = _canonical_fqn(cur, fqn)
        if canonical is not None and canonical != fqn:
            fqn = canonical
            cur.execute(select_sql.format(match=match, order=order),
                        (fqn,) + type_params + (eff_limit, off))
            rows = cur.fetchall()

    edges = [
        {
            "from_fqn": r[0],
            "to_fqn": r[1],
            "raw_expression": _compact_expression(r[2]),
            "file": r[3],
            "line": r[4],
            "edge_type": r[5],
            "external": bool(r[6]),
            "location": f"{r[3]}:{r[4]}",
        }
        for r in rows
    ]

    # A short page starting at offset 0 is the whole answer. A full page may
    # hide more, and an empty page past the start says nothing about the total,
    # so both need a real count.
    if rows and len(rows) < eff_limit:
        total = off + len(rows)
    elif not rows and off == 0:
        total = 0
    else:
        cur.execute(f"SELECT COUNT(*) FROM edges WHERE {match};", (fqn,) + type_params)
        total = cur.fetchone()[0]

    truncated = (off + len(edges)) < total

    # Grouped overview so a hot symbol with tens of thousands of callers is
    # still answerable without dumping every row. Only worth computing when
    # the caller cannot see the full list.
    groups: List[Dict[str, Any]] = []
    if truncated:
        cur.execute(f"""
        SELECT {peer_col} AS peer, COUNT(*) AS n
        FROM edges
        WHERE {match}
        GROUP BY peer
        ORDER BY n DESC
        LIMIT 20;
        """, (fqn,) + type_params)
        groups = [{"fqn": r[0], "count": r[1]} for r in cur.fetchall()]

    conn.close()
    return {
        "fqn": fqn,
        "total": total,
        "offset": off,
        "limit": eff_limit,
        "returned": len(edges),
        "truncated": truncated,
        "edges": edges,
        "groups": groups,
    }


def get_callers(db_path: str, fqn: str, limit: Optional[int] = None,
                offset: int = 0) -> Dict[str, Any]:
    """All incoming call sites for a symbol, plus possible ones on the first page."""
    result = _query_edges(db_path, fqn, 'to', limit, offset)
    result["possible"] = (get_possible_callers(db_path, result["fqn"], limit)
                          if offset <= 0 else None)
    return result


def get_possible_callers(db_path: str, fqn: str,
                         limit: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """
    Call sites whose receiver type is unknown but whose method name matches.

    95% of the callers `callers` missed on a legacy benchmark were sitting in the index as
    DYNAMIC_UNRESOLVED -- `$obj->writeLog()` where nothing says what `$obj` is.
    They are listed only when the method name is declared by exactly one class
    in the index; then the match is a strong hint, though still not proof (an
    unindexed class -- a PHP built-in, excluded code -- may have the same
    method). With two or more declaring classes nothing is attributed and only
    the count is reported: attributing them would be guessing.

    Returns None for a non-method or for an index built before callee_name.
    """
    if '::' not in fqn:
        return None
    name = fqn.rsplit('::', 1)[1].lower()
    if not name or name.startswith('$'):
        return None
    conn, _ = get_connection(db_path)
    cur = conn.cursor()
    try:
        if 'callee_name' not in {r[1] for r in cur.execute("PRAGMA table_info(edges);")}:
            return None
        if cur.execute("SELECT 1 FROM symbols WHERE fqn = ? AND type = 'method' LIMIT 1;",
                       (fqn,)).fetchone() is None:
            return None
        # A PHP call site never reaches a JS method and the other way round: both
        # the declaring classes and the call sites are taken from the method's language.
        sym_file = cur.execute("SELECT file FROM symbols WHERE fqn = ? AND type = 'method' "
                               "LIMIT 1;", (fqn,)).fetchone()[0]
        same_lang = JS_FILE_SQL if sym_file.lower().endswith(tuple(JS_DIALECTS)) \
            else f"NOT {JS_FILE_SQL}"
        declared = cur.execute(
            f"SELECT COUNT(DISTINCT parent_class) FROM symbols "
            f"WHERE type = 'method' AND {METHOD_NAME_SQL} = ? AND {same_lang};",
            (name,)).fetchone()[0]
        total = cur.execute(f"SELECT COUNT(*) FROM edges WHERE callee_name = ? AND {same_lang};",
                            (name,)).fetchone()[0]
        if not total:
            return None
        edges: List[Dict[str, Any]] = []
        if declared == 1:
            eff_limit = _clamp_limit(limit, DEFAULT_EDGE_LIMIT)
            for r in cur.execute(
                    f"SELECT from_fqn, raw_expression, file, line FROM edges "
                    f"WHERE callee_name = ? AND {same_lang} ORDER BY file, line, from_fqn LIMIT ?;",
                    (name, eff_limit)):
                edges.append({
                    "from_fqn": r[0], "raw_expression": _compact_expression(r[1]),
                    "file": r[2], "line": r[3], "location": f"{r[2]}:{r[3]}",
                    "edge_type": "DYNAMIC_UNRESOLVED",
                })
        return {"name": name, "declared_in": declared, "total": total,
                "returned": len(edges), "truncated": len(edges) < total and declared == 1,
                "edges": edges}
    finally:
        conn.close()


def get_callees(db_path: str, fqn: str, limit: Optional[int] = None,
                offset: int = 0) -> Dict[str, Any]:
    """
    All outgoing edges from a symbol.

    Deliberately unfiltered: this returned every edge type before `impl`/`uses`
    existed, and narrowing it now would change behaviour callers may rely on.
    The new commands add a discoverable path to inheritance; they do not take
    anything away from this one.
    """
    return _query_edges(db_path, fqn, 'from', limit, offset)


def get_implementors(db_path: str, fqn: str, limit: Optional[int] = None,
                     offset: int = 0) -> Dict[str, Any]:
    """Types that extend, implement or use this class/interface/trait."""
    return _query_edges(db_path, fqn, 'to', limit, offset, RELATION_EDGE_TYPES)


def get_supertypes(db_path: str, fqn: str, limit: Optional[int] = None,
                   offset: int = 0) -> Dict[str, Any]:
    """Types this class extends, implements or uses."""
    return _query_edges(db_path, fqn, 'from', limit, offset, RELATION_EDGE_TYPES)


# ------------------------------------------------------------------------------
# Text formatters (CLI + MCP wire format)
# ------------------------------------------------------------------------------

def _truncation_note(result: Dict[str, Any], noun: str) -> Optional[str]:
    if not result.get("truncated"):
        return None
    shown = result["offset"] + result["returned"]
    return (
        f"-- showing {result['offset'] + 1}-{shown} of {result['total']} {noun}; "
        f"narrow the query or page with --offset {shown}"
    )


def format_find(result: Dict[str, Any]) -> str:
    lines = [
        f"SYM | {s['fqn']} | {s['signature']} | {s['location']}"
        for s in result["symbols"]
    ]
    note = _truncation_note(result, "symbols")
    if note:
        lines.append(note)
    return '\n'.join(lines)


def format_code(result: Dict[str, Any]) -> str:
    """
    Renders source code. Warning headers are emitted only when something is
    actually wrong, so unambiguous fresh symbols still return pure source.
    """
    header: List[str] = []
    if result.get("type") == 'route':
        # The registering line alone (`Route::get('/all', 'all')` in a shared
        # include) says nothing about the prefix, controller or name in force.
        header.append(f"// route: {result['signature']}")
    if result.get("stale"):
        header.append(
            f"// [cgm warning] '{result['file']}' changed since indexing; "
            f"line range {result['line_start']}-{result['line_end']} may be stale. Re-index."
        )
    if result.get("ambiguous"):
        # One FQN can be declared in dozens of files; listing them all produced a
        # single 3.3KB warning line. Name a few and state the remainder.
        alternatives = result["alternatives"]
        shown = alternatives[:MAX_ALTERNATIVES_SHOWN]
        alts = ", ".join(a["location"] for a in shown)
        if len(alternatives) > len(shown):
            alts += f", and {len(alternatives) - len(shown)} more"
        header.append(
            f"// [cgm warning] '{result['fqn']}' is declared in "
            f"{len(alternatives) + 1} places; showing {result['file']}:"
            f"{result['line_start']}-{result['line_end']}. Others: {alts}"
        )
    if header:
        return '\n'.join(header) + '\n' + result["code"]
    return result["code"]


def _external_suffix(edge: Dict[str, Any]) -> str:
    """Marks a target that resolved cleanly but is not in this index."""
    return " (external)" if edge.get("external") else ""


def format_callers(result: Dict[str, Any]) -> str:
    lines = [
        f"CALL | {e['from_fqn']} | {e['location']} | {e['edge_type']}"
        for e in result["edges"]
    ]
    possible_lines = _format_possible_callers(result.get("possible"))
    note = _truncation_note(result, "callers")
    if note:
        lines.append(note)
        # Only worth printing when it actually condenses something. For a
        # one-to-one relation (138 subclasses, one edge each) it was 20 lines
        # of "--   1  X" -- noise dressed as a summary.
        groups = result.get("groups") or []
        if groups and groups[0]["count"] > 1:
            lines.append("-- top callers by volume:")
            for g in groups:
                lines.append(f"--   {g['count']:>6}  {g['fqn']}")
    lines.extend(possible_lines)
    return '\n'.join(lines)


def _format_possible_callers(possible: Optional[Dict[str, Any]]) -> List[str]:
    """
    Rendered after the confirmed rows and never as `CALL |`, so anything that
    parses the frozen callers format keeps seeing exactly what it saw before.
    """
    if not possible:
        return []
    name, total = possible["name"], possible["total"]
    if possible["declared_in"] != 1:
        return [f"-- {total} more call site{'s' if total != 1 else ''} of ->{name}() with an "
                f"unknown receiver; {name} is declared in {possible['declared_in']} classes, "
                f"so they are not attributed"]
    lines = [f"-- possible callers: receiver type unknown, but {name} is declared only "
             f"in this class (an unindexed class could still match):"]
    for e in possible["edges"]:
        lines.append(f"MAYBE | {e['from_fqn']} | {e['location']} | {e['raw_expression']}")
    if possible["truncated"]:
        lines.append(f"-- showing {possible['returned']} of {total} possible callers; "
                     f"use --limit 0 for all")
    return lines


# ---- trace: bounded transitive callers / callees ------------------------------
# Edges that mean "control can get from A to B": calls (incl. dispatches, form
# events), routes (JS -> route, route -> handler) and includes. Inheritance is not
# reachability; DYNAMIC_UNRESOLVED has no target.
TRACE_EDGE_TYPES = ('CALLS', 'ROUTE', 'INCLUDES')
MAX_TRACE_DEPTH = 8
# Symbols expanded at most per walk: a hot base method has thousands of callers, and
# the walk issues one indexed query per symbol.
MAX_TRACE_NODES = 5000


def get_trace(db_path: str, fqn: str, direction: str = 'up', depth: int = 3,
              limit: Optional[int] = None, to: Optional[str] = None) -> Dict[str, Any]:
    """
    Breadth-first walk over TRACE_EDGE_TYPES from `fqn`: 'up' follows callers,
    'down' callees. Every symbol is reached once, by a shortest path (cycles end
    there). `to` stops at that symbol and returns the path to it. External
    targets are leaves. Entry points (up) are `route:` symbols and symbols the
    walk expanded and found uncalled (a top-level script's `file:`, a JS
    handler); a symbol at the depth limit was not expanded, so it is not one.
    """
    if direction not in ('up', 'down'):
        raise ValueError("direction must be 'up' or 'down'")
    depth = max(1, min(int(depth or 3), MAX_TRACE_DEPTH))
    eff_limit = _clamp_limit(limit, DEFAULT_EDGE_LIMIT)
    types_sql = ','.join(f"'{t}'" for t in TRACE_EDGE_TYPES)
    if direction == 'up':
        sql = (f"SELECT from_fqn, edge_type, file, line, 0 FROM edges WHERE to_fqn = ? "
               f"AND edge_type IN ({types_sql}) ORDER BY file, line, id;")
    else:
        sql = (f"SELECT to_fqn, edge_type, file, line, is_external FROM edges WHERE from_fqn = ? "
               f"AND to_fqn IS NOT NULL AND edge_type IN ({types_sql}) ORDER BY line, id;")
    conn, _ = get_connection(db_path)
    try:
        cur = conn.cursor()
        known = cur.execute("SELECT 1 FROM symbols WHERE fqn = ? LIMIT 1;", (fqn,)).fetchone()
        if known is None and cur.execute(
                "SELECT 1 FROM edges WHERE to_fqn = ? OR from_fqn = ? LIMIT 1;", (fqn, fqn)).fetchone() is None:
            raise ValueError(f"Symbol '{fqn}' not found.")
        if to is not None and cur.execute("SELECT 1 FROM symbols WHERE fqn = ? LIMIT 1;",
                                          (to,)).fetchone() is None and cur.execute(
                "SELECT 1 FROM edges WHERE to_fqn = ? LIMIT 1;", (to,)).fetchone() is None:
            raise ValueError(f"Target symbol '{to}' not found (use the full FQN, as find prints it).")
        # fqn -> (depth, parent fqn, edge_type, file, line, is_external)
        seen: Dict[str, Tuple[int, Optional[str], str, str, int, int]] = {fqn: (0, None, '', '', 0, 0)}
        frontier = [fqn]
        no_more: Set[str] = set()
        expanded = 0
        stopped = False
        found = to is not None and to == fqn
        for d in range(1, depth + 1):
            nxt: List[str] = []
            for node in frontier:
                if found:
                    break
                if expanded >= MAX_TRACE_NODES:
                    stopped = True
                    break
                if node != fqn and seen[node][5]:
                    continue
                expanded += 1
                rows = cur.execute(sql, (node,)).fetchall()
                if not rows:
                    no_more.add(node)
                for other, etype, efile, eline, ext in rows:
                    if other in seen:
                        continue
                    seen[other] = (d, node, etype, efile, eline, ext)
                    nxt.append(other)
                    if to is not None and other == to:
                        found = True
                        break
            if found or stopped or not nxt:
                break
            frontier = nxt
    finally:
        conn.close()

    def path_to(node: str) -> List[Dict[str, Any]]:
        hops = []
        while seen[node][1] is not None:
            d, parent, etype, efile, eline, _ext = seen[node]
            hops.append({"from": parent, "to": node, "edge_type": etype, "location": f"{efile}:{eline}"})
            node = parent
        hops.reverse()
        return hops

    result: Dict[str, Any] = {"fqn": fqn, "direction": direction, "depth": depth,
                              "stopped": stopped, "to": to}
    if to is not None:
        result["path"] = path_to(to) if to in seen else None
        return result
    nodes = [{"fqn": n, "depth": v[0], "via": v[1], "edge_type": v[2],
              "location": f"{v[3]}:{v[4]}", "external": bool(v[5])}
             for n, v in seen.items() if n != fqn]
    nodes.sort(key=lambda r: (r["depth"], r["fqn"]))
    entries = []
    if direction == 'up':
        for r in nodes:
            if r["fqn"].startswith('route:') or r["fqn"] in no_more:
                hops = path_to(r["fqn"])
                entries.append({"fqn": r["fqn"], "depth": r["depth"],
                                "chain": [h["to"] for h in reversed(hops)][1:] + [fqn]})
    result.update({"total": len(nodes), "returned": min(len(nodes), eff_limit),
                   "truncated": len(nodes) > eff_limit, "nodes": nodes[:eff_limit],
                   "entries": entries})
    return result


def format_trace(result: Dict[str, Any]) -> str:
    fqn, direction, depth = result["fqn"], result["direction"], result["depth"]
    lines: List[str] = []
    if result.get("to") is not None:
        path = result["path"]
        if path is None:
            lines.append(f"-- no path from {fqn} to {result['to']} going {direction} within "
                         f"{depth} hops" + (" (walk stopped early, see MAX_TRACE_NODES)"
                                            if result["stopped"] else ""))
            return '\n'.join(lines)
        lines.append(f"PATH | {' > '.join([fqn] + [h['to'] for h in path])}")
        for h in path:
            lines.append(f"HOP | {h['from']} -> {h['to']} | {h['location']} | {h['edge_type']}")
        return '\n'.join(lines)
    noun = 'callers' if direction == 'up' else 'callees'
    entries = result["entries"]
    for e in entries[:20]:
        # Shortest chain from the entry point down to the traced symbol.
        lines.append(f"ENTRY | {e['fqn']} | {e['depth']} hop{'s' if e['depth'] != 1 else ''}: "
                     f"{' > '.join([e['fqn']] + e['chain'])}")
    if len(entries) > 20:
        lines.append(f"-- {len(entries) - 20} more entry points")
    tag = 'UP' if direction == 'up' else 'DOWN'
    for r in result["nodes"]:
        ext = ' (external)' if r["external"] else ''
        lines.append(f"{tag} {r['depth']} | {r['fqn']}{ext} | {r['location']} | {r['edge_type']} "
                     f"| via {r['via']}")
    if result["truncated"]:
        lines.append(f"-- showing {result['returned']} of {result['total']} {noun} within "
                     f"{depth} hops; lower --depth or raise --limit")
    elif not result["nodes"]:
        lines.append(f"-- no {noun} within {depth} hops")
    if result["stopped"]:
        lines.append(f"-- walk stopped after expanding {MAX_TRACE_NODES} symbols; totals are "
                     f"a lower bound")
    return '\n'.join(lines)


def query_trace(db_path: str, fqn: str, direction: str = 'up', depth: int = 3,
                limit: Optional[int] = None, to: Optional[str] = None) -> str:
    return format_trace(get_trace(db_path, fqn, direction, depth, limit, to))


def format_callees(result: Dict[str, Any]) -> str:
    lines = []
    for e in result["edges"]:
        if e["edge_type"] == 'DYNAMIC_UNRESOLVED' or e["to_fqn"] is None:
            expr = e["raw_expression"] or ''
            lines.append(f"CALL | (unresolved: {expr}) | {e['location']} | DYNAMIC_UNRESOLVED")
        else:
            lines.append(
                f"CALL | {e['to_fqn']}{_external_suffix(e)} | "
                f"{e['location']} | {e['edge_type']}"
            )
    note = _truncation_note(result, "callees")
    if note:
        lines.append(note)
    return '\n'.join(lines)


def format_symbol_list(result: Dict[str, Any], noun: str = "symbols") -> str:
    """Renders a symbol listing (shared by `find` and `file`)."""
    lines = [
        f"SYM | {s['type']:<9} | {s['fqn']} | {s['signature']} | {s['location']}"
        for s in result["symbols"]
    ]
    note = _truncation_note(result, noun)
    if note:
        lines.append(note)
    return '\n'.join(lines)


def format_relations(result: Dict[str, Any], direction: str) -> str:
    """
    Renders inheritance edges with the edge type as the row prefix.

    A separate formatter from format_callers on purpose: `callers` output is
    documented and parsed elsewhere, so its `CALL | ` prefix stays as it is.
    """
    peer = 'from_fqn' if direction == 'to' else 'to_fqn'
    lines = []
    for e in result["edges"]:
        target = e[peer] or '?'
        suffix = _external_suffix(e) if direction == 'from' else ''
        lines.append(f"{e['edge_type']:<10} | {target}{suffix} | {e['location']}")
    note = _truncation_note(result, "relations")
    if note:
        lines.append(note)
    return '\n'.join(lines)


# ------------------------------------------------------------------------------
# Thin text wrappers retained for the CLI and MCP tools
# ------------------------------------------------------------------------------

def query_find(db_path: str, query: str, limit: Optional[int] = None, offset: int = 0,
               types: Optional[List[str]] = None) -> str:
    return format_find(find_symbols(db_path, query, limit, offset, types))


def query_file(db_path: str, path: str, limit: Optional[int] = None, offset: int = 0) -> str:
    return format_symbol_list(list_file_symbols(db_path, path, limit, offset))


def query_impl(db_path: str, fqn: str, limit: Optional[int] = None, offset: int = 0) -> str:
    return format_relations(get_implementors(db_path, fqn, limit, offset), 'to')


def query_uses(db_path: str, fqn: str, limit: Optional[int] = None, offset: int = 0) -> str:
    return format_relations(get_supertypes(db_path, fqn, limit, offset), 'from')


def query_code(db_path: str, fqn: str, file: Optional[str] = None,
               line_start: Optional[int] = None) -> str:
    return format_code(get_symbol_code(db_path, fqn, file, line_start))


def get_index_status(db_path: str) -> Dict[str, Any]:
    """
    How far an agent can trust the graph: when it was built, its edge buckets
    per language, and how many indexed files were edited or deleted since.
    Files are compared by (size, mtime_ns) like --incremental, without reading
    them; a file added since indexing is not seen.
    """
    conn, root_path = get_connection(db_path)
    try:
        cur = conn.cursor()
        meta = dict(cur.execute("SELECT key, value FROM meta;").fetchall())
        totals = index_totals(cur)
        langs = language_totals(cur, totals)
        file_rows = cur.execute("SELECT file, size, mtime_ns FROM files;").fetchall()
    finally:
        conn.close()
    changed: List[str] = []
    deleted: List[str] = []
    for rel, size, mtime_ns in file_rows:
        try:
            st = os.stat(os.path.join(root_path or '', rel))
        except OSError:
            deleted.append(rel)
            continue
        if size is not None and (st.st_size != size or st.st_mtime_ns != mtime_ns):
            changed.append(rel)
    return {"root_path": root_path, "indexed_at": meta.get("indexed_at"),
            "index_format": meta.get("index_format"), "totals": totals, "languages": langs,
            "changed": changed, "deleted": deleted,
            "incremental_runs": int(meta.get("incremental_runs") or 0),
            "files_changed_since_full": int(meta.get("files_changed_since_full") or 0)}


def format_status(status: Dict[str, Any]) -> str:
    t = status["totals"]
    langs = status["languages"] or {'php': {
        "files": t["files"], "edges": t["edges"], "unresolved_edges": t["unresolved_edges"],
        "external_edges": t["external_edges"], "untargeted_edges": t["untargeted_edges"]}}
    lines = [f"indexed {status['indexed_at']} from {status['root_path']}",
             f"{t['files']:,} files, {t['symbols']:,} symbols, {t['edges']:,} edges"]
    lines += format_language_totals(langs)
    changed, deleted = status["changed"], status["deleted"]
    if changed or deleted:
        sample = ', '.join((changed + deleted)[:3])
        lines.append(f"STALE: {len(changed)} files edited, {len(deleted)} deleted since indexing "
                     f"(e.g. {sample}); answers about them may be wrong until re-indexed")
    else:
        lines.append("no indexed file edited or deleted since indexing (new files are not checked)")
    drift = drift_line(status["incremental_runs"], status["files_changed_since_full"])
    if drift:
        lines.append(drift)
    if status["index_format"] != INDEX_FORMAT:
        lines.append(f"built by an older cgm (format {status['index_format']}); re-index")
    return '\n'.join(lines)


def query_callers(db_path: str, fqn: str, limit: Optional[int] = None, offset: int = 0) -> str:
    return format_callers(get_callers(db_path, fqn, limit, offset))


def query_callees(db_path: str, fqn: str, limit: Optional[int] = None, offset: int = 0) -> str:
    return format_callees(get_callees(db_path, fqn, limit, offset))



# ==============================================================================
# Indexing Engine
# ==============================================================================

DEFAULT_SKIP_DIRS = {'node_modules'}
CGMIGNORE_NAME = '.cgmignore'

# Files are handed to workers in chunks so the per-task IPC cost is amortised
# across many parses instead of paid once per file.
PARALLEL_CHUNK = 200
PARALLEL_MIN_FILES = 400
# Self-test hook: a worker parsing the file at this relative path exits on the
# spot, as a tree-sitter segfault or the OOM killer would. Read at import, so it
# only takes effect in spawned workers started after it is set.
_CRASH_ON_FILE = os.environ.get('CGM_SELFTEST_CRASH_ON') or None
WORKER_DIED_ERROR = "parser process died on this file (tree-sitter crash or out of memory)"

# Module-level parser, created once per worker process by _worker_init; the JS/TS
# grammars on first use.
_WORKER_ENGINE: Optional['PHPParserEngine'] = None
_WORKER_JS_ENGINES: Dict[str, 'PHPParserEngine'] = {}


def load_cgmignore(root_folder: str) -> List[str]:
    """Reads optional .cgmignore (one fnmatch pattern per line, '#' comments)."""
    path = os.path.join(root_folder, CGMIGNORE_NAME)
    patterns: List[str] = []
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as fp:
                for line in fp:
                    line = line.strip()
                    if line and not line.startswith('#'):
                        patterns.append(line)
        except Exception:
            pass
    return patterns


def _is_excluded(rel_path: str, patterns: List[str]) -> bool:
    """Matches a relative path against fnmatch patterns, whole path or any segment."""
    if not patterns:
        return False
    norm = rel_path.replace(os.sep, '/')
    segments = norm.split('/')
    for pat in patterns:
        p = pat.rstrip('/')
        if fnmatch.fnmatch(norm, p) or fnmatch.fnmatch(norm, f"{p}/*"):
            return True
        if any(fnmatch.fnmatch(seg, p) for seg in segments):
            return True
    return False


def _is_source(rel_path: str, with_js: bool) -> bool:
    return rel_path.endswith('.php') or (with_js and js_dialect(rel_path) is not None)


def collect_php_files(target_path: str, exclude_patterns: List[str]) -> List[str]:
    """
    Collects the files to index under target_path -- .php, and JS/TS/Vue modules when
    their grammars are installed -- sorted for deterministic indexing.
    """
    php_files: List[str] = []
    with_js = js_grammars_available()
    if os.path.isfile(target_path):
        if _is_source(os.path.basename(target_path), with_js):
            php_files.append(target_path)
        return php_files

    for dirpath, dirnames, filenames in os.walk(target_path):
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith('.') and d not in DEFAULT_SKIP_DIRS
            and not _is_excluded(os.path.relpath(os.path.join(dirpath, d), target_path),
                                 exclude_patterns)
        ]
        for f in filenames:
            if not f.endswith('.php') and not with_js:
                continue
            full = os.path.join(dirpath, f)
            rel = os.path.relpath(full, target_path)
            if not _is_source(rel, with_js) or _is_excluded(rel, exclude_patterns):
                continue
            php_files.append(full)

    php_files.sort()
    return php_files


def _worker_init() -> None:
    global _WORKER_ENGINE
    _WORKER_ENGINE = PHPParserEngine()


def _parse_chunk(task: Tuple[List[str], str, str]) -> List[tuple]:
    """
    Parses a chunk of files in a worker process.

    Returns one tuple per file:
    (rel_path, has_error, symbols, raw_edges, error, hash, size, mtime_ns).
    Tree-sitter C nodes never cross the process boundary -- only the plain
    dataclasses produced by pass 1 are pickled back.
    """
    file_paths, target_path, indexed_at = task
    engine = _WORKER_ENGINE if _WORKER_ENGINE is not None else PHPParserEngine()
    out: List[tuple] = []
    for fpath in file_paths:
        rel_path = os.path.relpath(fpath, target_path)
        if _CRASH_ON_FILE and rel_path == _CRASH_ON_FILE:
            os._exit(70)
        try:
            with open(fpath, 'rb') as fp:
                st = os.fstat(fp.fileno())
                code_bytes = fp.read()
            fhash = hashlib.sha256(code_bytes).hexdigest()
            dialect = js_dialect(rel_path)
            if dialect is not None:
                syms, raw_edges, has_error = [], [], False
                if not is_minified(code_bytes):
                    vue = None
                    if dialect == 'vue':
                        code_bytes, dialect, vue = vue_script(code_bytes)
                    js_engine = _WORKER_JS_ENGINES.get(dialect)
                    if js_engine is None:
                        js_engine = _WORKER_JS_ENGINES[dialect] = JSParserEngine(dialect)
                    root, has_error = js_engine.parse_to_py_tree(code_bytes)
                    syms, raw_edges = parse_js_pass1(rel_path, code_bytes, fhash, root,
                                                     indexed_at, target_path, vue)
                out.append((rel_path, has_error, syms, raw_edges, None, fhash,
                            st.st_size, st.st_mtime_ns))
                continue
            if is_blade(rel_path):
                code_bytes = blade_to_php(code_bytes)
            root, has_error = engine.parse_to_py_tree(code_bytes)
            syms, raw_edges = parse_file_pass1(rel_path, code_bytes, fhash, root, indexed_at)
            out.append((rel_path, has_error, syms, raw_edges, None, fhash,
                        st.st_size, st.st_mtime_ns))
        except Exception as e:
            out.append((rel_path, False, [], [], str(e), None, None, None))
    return out


@dataclass
class ParseResult:
    """Pass 1 output for a set of files, in deterministic file order."""
    symbols: List[Symbol]
    raw_edges: List[RawEdge]
    # (file, hash, has_error, indexed_at, size, mtime_ns)
    file_rows: List[Tuple[str, str, int, str, Optional[int], Optional[int]]]
    clean: int
    syntax_errors: List[str]
    failed: List[Tuple[str, str]]
    # Container bindings and class aliases (kind 'binding' raw edges), split off
    # the raw edges: they feed the resolver and the `bindings` table.
    bindings: List[RawEdge] = field(default_factory=list)


def parse_files(files: List[str], target_path: str, indexed_at: str,
                jobs: Optional[int], verbose: bool = True) -> ParseResult:
    """Pass 1 over `files`, in a process pool when there are enough of them."""
    res = ParseResult([], [], [], 0, [], [])
    chunks = [files[i:i + PARALLEL_CHUNK] for i in range(0, len(files), PARALLEL_CHUNK)]
    if jobs is None:
        jobs = min(os.cpu_count() or 1, 8)
    use_parallel = jobs > 1 and len(files) >= PARALLEL_MIN_FILES
    if verbose:
        print(f"Pass 1: Parsing files and extracting symbols"
              f"{f' ({jobs} workers)' if use_parallel else ' (single process)'}...")

    def absorb(results: List[tuple]) -> None:
        for rel_path, has_error, syms, raw_edges, err, fhash, size, mtime_ns in results:
            if err is not None:
                res.failed.append((rel_path, err))
                continue
            if has_error:
                res.syntax_errors.append(rel_path)
            else:
                res.clean += 1
            if fhash:
                res.file_rows.append((rel_path, fhash, 1 if has_error else 0, indexed_at,
                                      size, mtime_ns))
            res.symbols.extend(syms)
            for raw in raw_edges:
                (res.bindings if raw.kind == 'binding' else res.raw_edges).append(raw)

    tasks = [(chunk, target_path, indexed_at) for chunk in chunks]
    done = 0

    def progress(n: int) -> None:
        nonlocal done
        done += n
        if verbose and (done % 5000 < PARALLEL_CHUNK or done == len(files)):
            print(f"  Processed {done}/{len(files)} files...")

    if use_parallel:
        for results in _parse_in_pool(tasks, jobs, verbose):
            absorb(results)
            progress(len(results))
    else:
        _worker_init()
        for task in tasks:
            results = _parse_chunk(task)
            absorb(results)
            progress(len(results))
    return res


def _parse_in_pool(tasks: List[Tuple[List[str], str, str]], jobs: int,
                   verbose: bool) -> Iterator[List[tuple]]:
    """
    Yields _parse_chunk results in submission order, so an index is
    byte-for-byte reproducible regardless of worker scheduling.

    A worker killed outright (tree-sitter segfault, OOM killer) used to hang
    multiprocessing.Pool.imap forever with the project lock held. Here the
    executor raises BrokenProcessPool instead: chunks that already finished
    keep their results, the rest are re-parsed in fresh one-worker pools, and
    a chunk that kills that pool too is parsed file by file so the one file
    that kills the parser is reported as failed and everything else indexed.
    """
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures.process import BrokenProcessPool
    ctx = multiprocessing.get_context('spawn')
    with ProcessPoolExecutor(max_workers=jobs, mp_context=ctx,
                             initializer=_worker_init) as pool:
        futures = [pool.submit(_parse_chunk, task) for task in tasks]
        for i, future in enumerate(futures):
            try:
                results = future.result()
            except BrokenProcessPool:
                break
            yield results
        else:
            return
    if verbose:
        print("  A parser process died; re-parsing the unfinished chunks one at a time...")
    for task, future in zip(tasks[i:], futures[i:]):
        if future.done() and not future.cancelled() and future.exception() is None:
            yield future.result()
        else:
            yield _parse_chunk_isolated(task, verbose)


def _parse_chunk_isolated(task: Tuple[List[str], str, str], verbose: bool) -> List[tuple]:
    """One chunk in its own worker; if that dies too, one file at a time."""
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures.process import BrokenProcessPool
    ctx = multiprocessing.get_context('spawn')
    try:
        with ProcessPoolExecutor(max_workers=1, mp_context=ctx,
                                 initializer=_worker_init) as pool:
            return pool.submit(_parse_chunk, task).result()
    except BrokenProcessPool:
        pass
    file_paths, target_path, indexed_at = task
    out: List[tuple] = []
    pool = None
    try:
        for fpath in file_paths:
            if pool is None:
                pool = ProcessPoolExecutor(max_workers=1, mp_context=ctx,
                                           initializer=_worker_init)
            try:
                out.extend(pool.submit(_parse_chunk, ([fpath], target_path, indexed_at)).result())
            except BrokenProcessPool:
                rel_path = os.path.relpath(fpath, target_path)
                if verbose:
                    print(f"  {rel_path}: {WORKER_DIED_ERROR}; skipped")
                out.append((rel_path, False, [], [], WORKER_DIED_ERROR, None, None, None))
                pool.shutdown(wait=False)
                pool = None
    finally:
        if pool is not None:
            pool.shutdown()
    return out


# ---- JS / TS / Vue modules ------------------------------------------------
# A second extractor beside the PHP one, producing the same Symbol/RawEdge rows. FQNs
# are path based, since JS has no namespaces: `file:<path>` is the module itself,
# `<path>:name` a top-level function, class or exported const, `<path>:Class::method`
# a method (also a method of a top-level object literal). Imports are resolved in two
# steps: pass 1 turns a specifier into a root-relative base path (relative paths,
# tsconfig/jsconfig `paths`, the `@`/`~` aliases of Nuxt and Vite) or `npm:<package>`;
# pass 2 (JSResolver) picks the file by extension and follows `export ... from`.
# A `.vue` file is parsed as its <script> blocks with every other byte blanked
# (newlines kept), so offsets and line numbers are those of the original file.
JS_DIALECTS = {'.js': 'js', '.jsx': 'js', '.mjs': 'js', '.cjs': 'js',
               '.ts': 'ts', '.mts': 'ts', '.cts': 'ts', '.tsx': 'tsx', '.vue': 'vue'}
JS_RESOLVE_EXTENSIONS = ('.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs', '.mts', '.cts', '.vue')
# Build output and vendored bundles, never source: Laravel's public/, dist/, build/.
JS_SKIP_SEGMENTS = frozenset(('public', 'dist', 'build', 'coverage'))
MAX_JS_BYTES = 1_000_000
# A file averaging more bytes per line than this is a minified bundle, not source.
MINIFIED_LINE_BYTES = 500
MAX_JS_EXPRESSION = 300
MAX_REEXPORT_DEPTH = 8
JS_FILE_SQL = "(" + " OR ".join(f"file LIKE '%{e}'" for e in sorted(JS_DIALECTS)) + ")"
# Globals of the JS runtime and the browser: calls to them are external, like PHP's
# built-in functions, instead of unresolved.
JS_GLOBALS = frozenset((
    'console', 'JSON', 'Math', 'Object', 'Array', 'Promise', 'Number', 'String', 'Boolean',
    'Date', 'RegExp', 'Error', 'TypeError', 'Map', 'Set', 'WeakMap', 'WeakSet', 'Symbol',
    'Reflect', 'Intl', 'URL', 'URLSearchParams', 'FormData', 'Blob', 'File', 'Headers',
    'Request', 'Response', 'AbortController', 'Event', 'CustomEvent', 'IntersectionObserver',
    'MutationObserver', 'ResizeObserver', 'BigInt', 'ArrayBuffer', 'Uint8Array', 'TextEncoder',
    'TextDecoder', 'window', 'document', 'navigator', 'location', 'history', 'localStorage',
    'sessionStorage', 'globalThis', 'performance', 'crypto',
    'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'requestAnimationFrame',
    'cancelAnimationFrame', 'queueMicrotask', 'structuredClone', 'fetch', 'alert', 'confirm',
    'prompt', 'parseInt', 'parseFloat', 'isNaN', 'isFinite', 'encodeURIComponent',
    'decodeURIComponent', 'encodeURI', 'decodeURI', 'atob', 'btoa', 'addEventListener',
    'removeEventListener', 'getComputedStyle', 'matchMedia', 'require',
))
# Vue/Nuxt calls returning a reactive wrapper: a member called on the local (in a
# template, where refs unwrap) belongs to the wrapped value, which is not known.
JS_REACTIVE_CALLS = frozenset((
    'ref', 'shallowRef', 'computed', 'reactive', 'shallowReactive', 'readonly',
    'shallowReadonly', 'toRef', 'toRefs', 'customRef', 'useState', 'useCookie', 'storeToRefs',
    'toValue', 'unref', 'toRaw',
))
# ExtJS: config keys naming a class by alias, and the alias prefix they use.
EXT_TYPE_KEYS = {'xtype': 'widget.', 'ptype': 'plugin.'}
# `scope_class` of a js_extends edge whose target is an ExtJS class name (`extend: 'X'`).
EXT_CLASS_SCOPE = 'ext:'
_JS_FUNCTION_NODES = ('function_declaration', 'generator_function_declaration')
_JS_FUNCTION_VALUES = ('arrow_function', 'function_expression', 'function',
                       'generator_function')
_JS_CLASS_NODES = ('class_declaration', 'abstract_class_declaration')
_JS_CLASS_VALUES = ('class',)
_JS_NAME_NODES = ('identifier', 'type_identifier')
_JS_MEMBER_NAMES = ('property_identifier', 'private_property_identifier', 'identifier')
_JS_SCOPE_RESET = ('function_declaration', 'generator_function_declaration',
                   'function_expression', 'function', 'generator_function')
_VUE_SCRIPT = re.compile(rb'<script\b([^>]*)>(.*?)</script\s*>', re.S | re.I)
_VUE_BLOCK = re.compile(rb'<(script|style)\b[^>]*>.*?</\1\s*>', re.S | re.I)
_VUE_TEMPLATE_OPEN = re.compile(rb'<template\b', re.I)
_VUE_TEMPLATE_CLOSE = re.compile(rb'</template\s*>', re.I)
_VUE_MUSTACHE = re.compile(rb'\{\{(.*?)\}\}', re.S)
_VUE_TAG_NAME = re.compile(rb'[A-Za-z][\w.:-]*')
_VUE_ATTR_NAME = re.compile(rb'[^\s=/>"\']+')
_VUE_UNQUOTED = re.compile(rb'[^\s>]+')
_VUE_FOR_ALIAS = re.compile(rb'[^"\']*?\s(?:in|of)\s')
_JS_PATH = re.compile(rb'\s*[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*\s*')
# Vue's own components (compared lower-cased, dashes dropped): not project components.
VUE_BUILTIN_TAGS = frozenset(('template', 'slot', 'component', 'transition', 'transitiongroup',
                              'keepalive', 'teleport', 'suspense'))
# <script setup> compiler macros: calls into Vue, not unknown functions.
VUE_MACROS = frozenset(('defineProps', 'defineEmits', 'defineExpose', 'defineOptions',
                        'defineSlots', 'defineModel', 'withDefaults'))
VUE_EMIT_CALLS = frozenset(('emit', '$emit', 'this.$emit'))
# Options API keys whose members are the component's methods.
VUE_MEMBER_GROUPS = frozenset(('methods', 'computed'))
VUE_OPTION_KEYS = frozenset(('methods', 'computed', 'watch', 'data', 'props', 'components',
                             'emits', 'setup', 'mounted', 'created'))
_VUE_LANG = re.compile(rb'''\blang\s*=\s*["']?(\w+)''', re.I)
_JSON_COMMENT = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.S)


def js_dialect(rel_path: str) -> Optional[str]:
    """'js' | 'ts' | 'tsx' | 'vue' for a file the JS extractor reads, else None."""
    low = rel_path.lower()
    if low.endswith('.d.ts') or low.endswith('.min.js'):
        return None
    dialect = JS_DIALECTS.get(os.path.splitext(low)[1])
    if dialect is None:
        return None
    if JS_SKIP_SEGMENTS.intersection(low.replace('\\', '/').split('/')[:-1]):
        return None
    return dialect


def is_minified(code: bytes) -> bool:
    return len(code) > MAX_JS_BYTES or (
        len(code) > 20_000 and len(code) / (code.count(b'\n') + 1) > MINIFIED_LINE_BYTES)


@dataclass
class VueTemplate:
    """What a SFC's <template> holds besides the expressions copied into the buffer."""
    # Byte ranges of template expressions (bisect on starts tells template from script).
    spans: List[Tuple[int, int]] = field(default_factory=list)
    # `@click="save"` / `@click="store.save"`: a handler named, not called.
    handlers: List[Tuple[int, int]] = field(default_factory=list)
    # Component tags: (name as written, start, end of the name).
    tags: List[Tuple[str, int, int]] = field(default_factory=list)
    # `<Child @remove="...">`: (index into `tags`, event, value's start, value's end).
    listeners: List[Tuple[int, str, int, int]] = field(default_factory=list)


def _vue_component_tag(name: str) -> bool:
    """`<NewsCard>`, `<news-card>`; not HTML/SVG elements or Vue's built-in components."""
    if '.' in name or ':' in name:
        return False
    if not (name[0].isupper() or '-' in name):
        return False
    return name.replace('-', '').lower() not in VUE_BUILTIN_TAGS


def _vue_attr(name: bytes) -> Optional[str]:
    """'expr' | 'handler' | 'for' for an attribute whose value is JavaScript, else None."""
    if name.startswith((b'@', b'v-on:')):
        return 'handler'
    if name.startswith((b':', b'.', b'v-bind:')) or name in (b'v-bind', b'v-on'):
        return 'expr'
    if name == b'v-for':
        return 'for'
    if name.startswith(b'v-') and not name.startswith(b'v-slot') and \
            name not in (b'v-else', b'v-cloak', b'v-pre', b'v-once'):
        return 'expr'
    return None


def _vue_template(code: bytes, out: bytearray, blocks: List[Tuple[int, int]]) -> VueTemplate:
    """
    Scans the root <template> of a SFC: copies every expression (mustaches, bound and
    directive attributes, handlers) into `out` at its own offsets, each starting with a
    `;` written over the first byte of its attribute name or `{{`, so the JS grammar
    reads them as statements of the module. Comments and quotes stay blanked.
    """
    tpl = VueTemplate()
    inside = lambda pos: any(a <= pos < b for a, b in blocks)
    starts = [m.start() for m in _VUE_TEMPLATE_OPEN.finditer(code) if not inside(m.start())]
    closes = [m.start() for m in _VUE_TEMPLATE_CLOSE.finditer(code) if not inside(m.start())]
    if not starts or not closes:
        return tpl
    gt = code.find(b'>', starts[0])
    if gt < 0 or closes[-1] <= gt:
        return tpl
    pos, end = gt + 1, closes[-1]

    def expression(stmt: int, start: int, stop: int) -> None:
        if stop <= start:
            return
        out[stmt] = ord(';')
        out[start:stop] = code[start:stop]
        tpl.spans.append((stmt, stop))

    def mustaches(a: int, b: int) -> None:
        for m in _VUE_MUSTACHE.finditer(code, a, b):
            expression(m.start(), m.start(1), m.end(1))

    while pos < end:
        lt = code.find(b'<', pos, end)
        if lt < 0:
            mustaches(pos, end)
            break
        mustaches(pos, lt)
        if code.startswith(b'<!--', lt):
            close = code.find(b'-->', lt, end)
            pos = close + 3 if close >= 0 else end
            continue
        m = _VUE_TAG_NAME.match(code, lt + 1)
        if m is None:
            gt = code.find(b'>', lt, end)
            pos = gt + 1 if gt >= 0 and code[lt + 1:lt + 2] == b'/' else lt + 1
            continue
        name = m.group().decode('utf-8', errors='replace')
        component = _vue_component_tag(name)
        if component:
            tpl.tags.append((name, m.start(), m.end()))
        j = m.end()
        while j < end:
            while j < end and code[j] in b' \t\r\n':
                j += 1
            if j >= end or code[j] == ord('>'):
                j += 1
                break
            if code.startswith(b'/>', j):
                j += 2
                break
            a = _VUE_ATTR_NAME.match(code, j)
            if a is None:
                j += 1
                continue
            attr, name_start, j = a.group(), a.start(), a.end()
            k = j
            while k < end and code[k] in b' \t\r\n':
                k += 1
            if k >= end or code[k] != ord('='):
                continue
            k += 1
            while k < end and code[k] in b' \t\r\n':
                k += 1
            if k < end and code[k] in b'"\'':
                close = code.find(code[k:k + 1], k + 1, end)
                if close < 0:
                    j = end
                    break
                v_start, v_end, j = k + 1, close, close + 1
            else:
                u = _VUE_UNQUOTED.match(code, k)
                v_start, v_end = k, (u.end() if u else k)
                j = max(v_end, k + 1)
            kind = _vue_attr(attr)
            if kind == 'for':
                alias = _VUE_FOR_ALIAS.match(code, v_start, v_end)
                v_start = alias.end() if alias else v_end
            if kind is not None:
                expression(name_start, v_start, v_end)
                path = _JS_PATH.match(code, v_start, v_end) if kind == 'handler' else None
                if path is not None and path.end() == v_end:
                    tpl.handlers.append((v_start, v_end))
                if kind == 'handler' and component:
                    event = attr[5:] if attr.startswith(b'v-on:') else attr[1:]
                    event = event.partition(b'.')[0].decode('utf-8', errors='replace')
                    if event and event[0] != '[':   # not `@[dynamic]`
                        tpl.listeners.append((len(tpl.tags) - 1, event, v_start, v_end))
        pos = j
    return tpl


def vue_script(code: bytes) -> Tuple[bytes, str, VueTemplate]:
    """
    The <script> blocks of a SFC in place and its template's expressions as statements
    (see _vue_template), every other byte but newlines blanked.
    """
    out = bytearray(re.sub(rb'[^\n]', b' ', code))
    dialect = 'js'
    blocks = [(m.start(), m.end()) for m in _VUE_BLOCK.finditer(code)]
    for m in _VUE_SCRIPT.finditer(code):
        out[m.start(2):m.end(2)] = m.group(2)
        lang = _VUE_LANG.search(m.group(1))
        if lang and lang.group(1).lower() in (b'ts', b'tsx'):
            dialect = lang.group(1).lower().decode()
    tpl = _vue_template(code, out, blocks)
    return bytes(out), dialect, tpl


class JSParserEngine(PHPParserEngine):
    """The same cursor-to-tuples walk over the JavaScript or TypeScript grammar."""

    def __init__(self, dialect: str):
        if dialect == 'js':
            import tree_sitter_javascript
            lang = tree_sitter_javascript.language()
        else:
            import tree_sitter_typescript
            lang = (tree_sitter_typescript.language_tsx() if dialect == 'tsx'
                    else tree_sitter_typescript.language_typescript())
        import tree_sitter
        self.language = tree_sitter.Language(lang)
        self.parser = tree_sitter.Parser(self.language)


def js_grammars_available() -> bool:
    try:
        import tree_sitter_javascript  # noqa: F401
        import tree_sitter_typescript  # noqa: F401
        return True
    except ImportError:
        return False


# Package roots and their aliases, per worker process: (root, {prefix: base}).
_JS_ROOTS: Dict[Tuple[str, str], Tuple[str, Dict[str, str]]] = {}


def _read_json_loose(path: str) -> Optional[dict]:
    """tsconfig.json allows comments and trailing commas; strip both."""
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as fp:
            text = fp.read()
    except OSError:
        return None
    text = _JSON_COMMENT.sub(lambda m: m.group(0) if m.group(0).startswith('"') else '', text)
    text = re.sub(r',(\s*[}\]])', r'\1', text)
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def js_package_root(target_path: str, rel_dir: str) -> Tuple[str, Dict[str, str]]:
    """
    The nearest directory with a package.json at or above `rel_dir` (root-relative,
    '' for the tree's root) and its import aliases, prefix -> root-relative base.
    """
    key = (target_path, rel_dir)
    if key in _JS_ROOTS:
        return _JS_ROOTS[key]
    d = rel_dir
    while d and not os.path.isfile(os.path.join(target_path, d, 'package.json')):
        d = posixpath.dirname(d)
    if d != rel_dir and rel_dir:
        result = js_package_root(target_path, d)
        _JS_ROOTS[key] = result
        return result
    root = d
    full = os.path.join(target_path, root)

    def join(*parts: str) -> str:
        path = posixpath.normpath(posixpath.join(root, *parts))
        return '' if path == '.' else path
    aliases: Dict[str, str] = {}
    nuxt = _NUXT_APPS[(target_path, root)] = _read_nuxt_app(target_path, root)
    if nuxt is not None:
        for p in ('~/', '@/'):
            aliases[p] = nuxt.src
        for p in ('~~/', '@@/'):
            aliases[p] = join('')
    elif os.path.isdir(os.path.join(full, 'resources', 'js')):
        aliases['@/'] = join('resources', 'js')
    elif os.path.isdir(os.path.join(full, 'src')):
        aliases['@/'] = join('src')
    for name in ('tsconfig.json', 'jsconfig.json'):
        conf = _read_json_loose(os.path.join(full, name))
        opts = (conf or {}).get('compilerOptions') or {}
        paths = opts.get('paths') if isinstance(opts, dict) else None
        if not isinstance(paths, dict):
            continue
        base = opts.get('baseUrl') or '.'
        for pat, targets in paths.items():
            if not (isinstance(pat, str) and isinstance(targets, list) and targets
                    and isinstance(targets[0], str)):
                continue
            tgt = targets[0]
            if pat.endswith('/*') and tgt.endswith('/*'):
                aliases[pat[:-1]] = join(base, tgt[:-2]) + '/'
            elif '*' not in pat and '*' not in tgt:
                aliases[pat] = join(base, tgt)
        break
    # Bases end with '/' when they stand for a directory prefix.
    # ('' is the tree's root itself: `~/x` is then `x`.)
    aliases = {p: (b.rstrip('/') + '/' if p.endswith('/') and b else b)
               for p, b in aliases.items()}
    _JS_ROOTS[key] = (root, aliases)
    return _JS_ROOTS[key]


def js_spec_base(spec: str, rel_path: str, target_path: str) -> Optional[str]:
    """
    'path:<root-relative base>' for a project module, 'npm:<spec>' for a package, or
    None when the specifier leaves the tree. The base has no extension chosen yet.
    """
    rel_dir = posixpath.dirname(rel_path.replace('\\', '/'))
    if spec.startswith('./') or spec.startswith('../') or spec in ('.', '..'):
        base = posixpath.normpath(posixpath.join(rel_dir, spec))
    else:
        root, aliases = js_package_root(target_path, rel_dir)
        hit = None
        for prefix in sorted(aliases, key=len, reverse=True):
            if spec == prefix.rstrip('/') or spec.startswith(prefix):
                hit = prefix
                break
        if hit is not None:
            rest = spec[len(hit):] if spec.startswith(hit) else ''
            base = posixpath.normpath(aliases[hit] + rest) if rest else aliases[hit].rstrip('/')
        elif spec.startswith('/'):
            base = posixpath.normpath(posixpath.join(root, spec.lstrip('/')))
        else:
            return 'npm:' + spec
    if base == '..' or base.startswith('../'):
        return None
    return 'path:' + ('' if base == '.' else base)


# ---- Nuxt auto-imports ----------------------------------------------------
# In a Nuxt app nothing imports `useApi()`, `<NewsCard>` or `ref()`: Nuxt scans
# composables/, utils/, shared/utils/, server/utils/ (and Pinia's stores/) for exports,
# components/ for components named after their path, and registers Vue's, Nuxt's and
# its modules' functions. Pass 1 records what each scanned file exports as a
# `nuxt_import` binding (`nuxt:<root>|<context>|<name>` -> `<module>|<export>`) and turns
# a call of an undeclared name into a kind 'js_auto' edge; pass 2 picks the project's
# export first, then the framework's (an external `npm:` target), else unresolved.
_NUXT_VUE = ('ref shallowRef computed reactive shallowReactive readonly shallowReadonly watch '
             'watchEffect watchPostEffect watchSyncEffect toRef toRefs toValue toRaw unref isRef '
             'isReactive isReadonly isProxy isShallow markRaw triggerRef customRef effectScope '
             'getCurrentScope onScopeDispose onWatcherCleanup nextTick defineComponent '
             'defineAsyncComponent h resolveComponent getCurrentInstance inject provide '
             'hasInjectionContext onMounted onBeforeMount onBeforeUpdate onUpdated onBeforeUnmount '
             'onUnmounted onActivated onDeactivated onErrorCaptured onRenderTracked '
             'onRenderTriggered onServerPrefetch useAttrs useSlots useCssModule useCssVars useId '
             'useModel useTemplateRef useShadowRoot mergeModels withCtx withDirectives withKeys '
             'withModifiers')
_NUXT_APP = ('useAsyncData useLazyAsyncData useNuxtData refreshNuxtData clearNuxtData useFetch '
             'useLazyFetch $fetch useCookie refreshCookie useRequestHeaders useRequestHeader '
             'useRequestEvent useRequestFetch useRequestURL setResponseStatus useResponseHeader '
             'useRoute useRouter navigateTo abortNavigation addRouteMiddleware '
             'defineNuxtRouteMiddleware setPageLayout definePageMeta defineRouteRules useState '
             'clearNuxtState useNuxtApp tryUseNuxtApp defineNuxtPlugin definePayloadPlugin '
             'defineNuxtComponent defineNuxtLink useRuntimeConfig updateRuntimeConfig useAppConfig '
             'defineAppConfig updateAppConfig useError showError clearError createError isNuxtError '
             'useHead useHeadSafe useSeoMeta useServerHead useServerHeadSafe useServerSeoMeta '
             'injectHead onNuxtReady callOnce useHydration useLoadingIndicator useRouteAnnouncer '
             'reloadNuxtApp prefetchComponents preloadComponents preloadRouteComponents '
             'prerenderRoutes isPrerendered onBeforeRouteLeave onBeforeRouteUpdate usePreviewMode '
             'useRuntimeHook onPrehydrate requestIdleCallback cancelIdleCallback defineNuxtConfig '
             '$route $router')
_NUXT_COMPONENTS = ('NuxtLink NuxtPage NuxtLayout NuxtLoadingIndicator NuxtErrorBoundary '
                    'NuxtWelcome NuxtRouteAnnouncer NuxtIsland NuxtClientFallback NuxtTime '
                    'ClientOnly DevOnly ServerPlaceholder NoScript Head Title Meta Link Style Base '
                    'Body Html')
_NUXT_H3 = ('defineEventHandler eventHandler defineLazyEventHandler lazyEventHandler '
            'defineRequestMiddleware defineResponseMiddleware createError isError sendError '
            'getQuery getValidatedQuery getRouterParam getRouterParams getValidatedRouterParams '
            'readBody readRawBody readValidatedBody readFormData readMultipartFormData getHeader '
            'getHeaders getRequestHeader getRequestHeaders setHeader setHeaders setResponseHeader '
            'setResponseHeaders appendHeader appendResponseHeader removeResponseHeader '
            'getResponseHeader getResponseHeaders getCookie setCookie deleteCookie parseCookies '
            'getMethod isMethod assertMethod getRequestURL getRequestHost getRequestProtocol '
            'getRequestIP setResponseStatus getResponseStatus sendRedirect sendStream '
            'sendNoContent send proxyRequest sendProxy fetchWithEvent getSession useSession '
            'updateSession clearSession sealSession handleCors appendCorsHeaders '
            'isPreflightRequest createEventStream')
_NUXT_NITRO = ('useRuntimeConfig useAppConfig useStorage useNitroApp defineNitroPlugin '
               'defineCachedEventHandler cachedEventHandler defineCachedFunction cachedFunction '
               'defineRenderHandler defineRouteMeta defineTask runTask useEvent getRouteRules '
               '$fetch defineNitroErrorHandler')
_NUXT_SCHEMA_ORG = ' '.join('define' + n for n in (
    'Address AggregateOffer AggregateRating Article Book BookEdition Breadcrumb Comment Course '
    'Event FoodEstablishment HowTo HowToStep Image ItemList JobPosting ListItem LocalBusiness '
    'Movie Offer OpeningHours Organization Person Place Product Question ReadAction Recipe '
    'Review SearchAction SoftwareApp Video VirtualLocation WebPage WebSite').split())
# Nuxt module -> (package, functions, components, server functions) it registers.
NUXT_MODULE_IMPORTS: Dict[str, List[Tuple[str, str, str, str]]] = {
    '@pinia/nuxt': [('pinia', 'defineStore storeToRefs acceptHMRUpdate usePinia', '', '')],
    '@nuxtjs/i18n': [('@nuxtjs/i18n',
                      'useI18n useLocalePath useLocaleRoute useSwitchLocalePath useLocaleHead '
                      'useRouteBaseName useBrowserLocale useCookieLocale useSetI18nParams '
                      'defineI18nConfig defineI18nLocale defineI18nRoute $t $rt $tm $te $d $n '
                      '$i18n $localePath $switchLocalePath $localeRoute $getRouteBaseName',
                      'NuxtLinkLocale SwitchLocalePathLink',
                      'useTranslation defineI18nLocaleDetector')],
    '@nuxt/image': [('@nuxt/image', 'useImage', 'NuxtImg NuxtPicture', '')],
    '@nuxt/content': [('@nuxt/content',
                       'queryCollection queryCollectionNavigation queryCollectionSearchSections '
                       'queryCollectionItemSurroundings', 'ContentRenderer',
                       'queryCollection')],
    '@vite-pwa/nuxt': [('@vite-pwa/nuxt', '', 'VitePwaManifest NuxtPwaManifest', '')],
    'nuxt-schema-org': [('nuxt-schema-org', 'useSchemaOrg ' + _NUXT_SCHEMA_ORG, '', '')],
    'nuxt-og-image': [('nuxt-og-image',
                       'defineOgImage defineOgImageComponent defineOgImageScreenshot', '', '')],
    '@nuxtjs/sitemap': [('@nuxtjs/sitemap', '', '', 'defineSitemapEventHandler asSitemapUrl')],
    '@nuxtjs/robots': [('@nuxtjs/robots', 'useRobotsRule defineRobotMeta', '', '')],
    'nuxt-site-config': [('nuxt-site-config',
                          'useSiteConfig updateSiteConfig createSitePathResolver withSiteUrl',
                          '', 'useSiteConfig')],
}
NUXT_MODULE_IMPORTS['@nuxtjs/seo'] = [e for m in ('nuxt-schema-org', 'nuxt-og-image',
                                                  '@nuxtjs/sitemap', '@nuxtjs/robots',
                                                  'nuxt-site-config')
                                      for e in NUXT_MODULE_IMPORTS[m]]
NUXT_MODULE_ALIASES = {'@nuxtjs/sitemap': ('@nuxtjs/sitemap', 'nuxt-site-config'),
                       '@nuxtjs/robots': ('@nuxtjs/robots', 'nuxt-site-config')}
# @vueuse/nuxt registers every VueUse function: `use*` and these.
VUEUSE_EXTRA = frozenset(('onClickOutside', 'onKeyStroke', 'onLongPress', 'onStartTyping',
                          'onElementRemoval', 'watchDebounced', 'watchThrottled', 'watchOnce',
                          'watchPausable', 'watchIgnorable', 'watchDeep', 'watchImmediate',
                          'whenever', 'until', 'refDebounced', 'refThrottled', 'refAutoReset',
                          'refWithControl', 'syncRef', 'syncRefs', 'computedAsync',
                          'computedEager', 'computedWithControl', 'templateRef',
                          'tryOnMounted', 'tryOnUnmounted', 'tryOnScopeDispose',
                          'createSharedComposable', 'createGlobalState', 'reactify',
                          'reactiveComputed', 'reactiveOmit', 'reactivePick', 'toReactive',
                          'unrefElement', 'isDefined', 'get', 'set'))
_VUEUSE_NAME = re.compile(r'use[A-Z0-9]')
_NUXT_CONFIG_STRIP = re.compile(
    r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`|//[^\n]*|/\*.*?\*/', re.S)
_NUXT_COMPONENT_MODE = re.compile(r'(?:\.(?:client|server))?(?:\.global|\.island)*$')


@dataclass
class NuxtApp:
    """What a Nuxt root auto-imports, read from its nuxt.config and directory layout."""
    root: str                                   # root-relative, '' for the tree's root
    src: str                                    # srcDir, root-relative to the tree
    # (directory, context, index files of subdirectories count); first match wins.
    import_dirs: List[Tuple[str, str, bool]]
    # (directory, name prefix, pathPrefix); the longest directory holding a file wins.
    component_dirs: List[Tuple[str, str, bool]]
    functions: Dict[str, str]                   # name -> external target, app side
    server_functions: Dict[str, str]            # name -> external target, server/
    components: Dict[str, str]                  # PascalName -> external target
    vueuse: bool = False

    def context(self, rel: str) -> str:
        """'server' | 'shared' | 'app': which auto-imports a file sees."""
        inner = rel[len(self.root) + 1:] if self.root else rel
        if inner.startswith('server/'):
            return 'server'
        if inner.startswith('shared/'):
            return 'shared'
        return 'app'

    def external(self, name: str, ctx: str) -> Optional[str]:
        """The framework's or a module's function `name` as an `npm:` target, else None."""
        if ctx == 'server':
            return self.server_functions.get(name)
        hit = self.functions.get(name)
        if hit is None and self.vueuse and (_VUEUSE_NAME.match(name) or name in VUEUSE_EXTRA):
            hit = f"npm:@vueuse/core:{name}"
        return hit

    def import_context(self, rel: str) -> Optional[str]:
        """The context whose auto-imports `rel`'s exports are, None for other files."""
        d, f = posixpath.split(rel)
        for dir_, ctx, index in self.import_dirs:
            if d == dir_ or (index and posixpath.dirname(d) == dir_
                             and f.split('.', 1)[0] == 'index'):
                return ctx
        return None

    def component_name(self, rel: str) -> Optional[str]:
        """The PascalCase name Nuxt registers `rel` under, None outside component dirs."""
        best = None
        for dir_, prefix, path_prefix in self.component_dirs:
            if rel.startswith(dir_ + '/' if dir_ else '') and (
                    best is None or len(dir_) > len(best[0])):
                best = (dir_, prefix, path_prefix)
        if best is None:
            return None
        dir_, prefix, path_prefix = best
        inner = rel[len(dir_) + 1:] if dir_ else rel
        sub, fname = posixpath.split(inner)
        stem = _NUXT_COMPONENT_MODE.sub('', fname.rsplit('.', 1)[0])
        if stem.lower() == 'index':
            stem = posixpath.basename(sub) if not path_prefix else ''
        prefix_parts = (_split_by_case(prefix) if prefix else []) + (
            _split_by_case(sub) if path_prefix and sub else [])
        parts = [p for p in _nuxt_name_segments(stem.replace('"', '').replace("'", ''),
                                                prefix_parts) if p]
        return ''.join(p[:1].upper() + p[1:] for p in parts) or None


def _split_by_case(text: str) -> List[str]:
    """scule's splitByCase: on `-_/.` and at case changes (`NewsCard` -> News, Card)."""
    parts: List[str] = []
    if not text:
        return parts
    buff = ''
    prev_upper: Optional[bool] = None
    prev_splitter: Optional[bool] = None
    for ch in text:
        if ch in '-_/.':
            parts.append(buff)
            buff = ''
            prev_upper = None
            continue
        upper = None if ch.isdigit() else ch != ch.lower()
        if prev_splitter is False:
            if prev_upper is False and upper is True:
                parts.append(buff)
                buff = ch
                prev_upper = upper
                continue
            if prev_upper is True and upper is False and len(buff) > 1:
                parts.append(buff[:-1])
                buff = buff[-1] + ch
                prev_upper = upper
                continue
        buff += ch
        prev_upper = upper
        prev_splitter = False
    parts.append(buff)
    return parts


def _nuxt_name_segments(file_name: str, prefix_parts: List[str]) -> List[str]:
    """Nuxt's resolveComponentNameSegments: a directory prefix the file name repeats is
    dropped (`base/BaseButton.vue` -> BaseButton, not BaseBaseButton)."""
    file_parts = _split_by_case(file_name)
    content = '/'.join(file_parts).lower()
    name_parts = [s for p in prefix_parts for s in _split_by_case(p)]
    matched: List[str] = []
    for index in range(len(prefix_parts) - 1, -1, -1):
        part = prefix_parts[index]
        matched[:0] = [p.lower() for p in _split_by_case(part)]
        suffix = '/'.join(matched)
        if content == suffix or content.startswith(suffix + '/') or (
                part.lower() == content and index + 1 < len(prefix_parts)
                and prefix_parts[index] == prefix_parts[index + 1]):
            del name_parts[index:]
    return name_parts + file_parts


def _bracketed(text: str, start: int) -> str:
    """The text inside the `[`/`{` at `start` up to its match (strings already blanked)."""
    depth = 0
    for i in range(start, len(text)):
        if text[i] in '[{(':
            depth += 1
        elif text[i] in ']})':
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
    return text[start + 1:]


def _nuxt_items(body: str, strings: List[str]) -> List[Tuple[str, str]]:
    """Top-level items of an array body: ('str', value) or ('obj', text) or ('arr', text);
    `strings` holds the literals blanked out of the text, in order (see _nuxt_config)."""
    items: List[Tuple[str, str]] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch in '[{':
            inner = _bracketed(body, i)
            items.append(('arr' if ch == '[' else 'obj', inner))
            i += len(inner) + 2
            continue
        m = re.match(r'\x00(\d+)\x00', body[i:])
        if m:
            items.append(('str', strings[int(m.group(1))]))
            i += m.end()
            continue
        i += 1
    return items


def _nuxt_config(full_root: str) -> Optional[Tuple[str, Callable[[str], Optional[str]], List[str]]]:
    """
    nuxt.config.* with strings replaced by `\\x00<n>\\x00` and comments dropped, a lookup of
    a key's literal string value, and the strings. None when the root is not a Nuxt app.
    Read with regular expressions, not run: a computed value is not seen.
    """
    for ext in ('ts', 'js', 'mjs'):
        path = os.path.join(full_root, f'nuxt.config.{ext}')
        if os.path.isfile(path):
            break
    else:
        return None
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as fp:
            raw = fp.read()
    except OSError:
        return None
    strings: List[str] = []

    def blank(m: 're.Match') -> str:
        s = m.group(0)
        if s.startswith(('//', '/*')):
            return ' '
        strings.append(s[1:-1])
        return f'\x00{len(strings) - 1}\x00'
    text = _NUXT_CONFIG_STRIP.sub(blank, raw)

    def value(key: str) -> Optional[str]:
        m = re.search(r'\b' + re.escape(key) + r'\s*:\s*\x00(\d+)\x00', text)
        return strings[int(m.group(1))] if m else None
    return text, value, strings


def _read_nuxt_app(target_path: str, root: str) -> Optional[NuxtApp]:
    full = os.path.join(target_path, root)
    conf = _nuxt_config(full)
    if conf is None:
        return None
    text, value, strings = conf

    def join(*parts: str) -> str:
        path = posixpath.normpath(posixpath.join(root, *parts))
        return '' if path == '.' else path
    src_dir = value('srcDir')
    if src_dir is not None:
        src = join(src_dir)
    else:
        app = os.path.join(full, 'app')
        src = join('app') if os.path.isdir(app) and (
            os.path.isdir(os.path.join(app, 'pages')) or os.path.isfile(os.path.join(app, 'app.vue'))
        ) else join('')

    def resolve_dir(path: str) -> str:
        for prefix, base in (('~~/', ''), ('@@/', ''), ('~/', None), ('@/', None)):
            if path.startswith(prefix) or path == prefix.rstrip('/'):
                rest = path[len(prefix):]
                return join(rest) if base == '' else posixpath.normpath(
                    posixpath.join(src, rest)) if rest else src
        return posixpath.normpath(posixpath.join(src, path))

    modules: Set[str] = set()
    m = re.search(r'\bmodules\s*:\s*\[', text)
    if m:
        for kind, item in _nuxt_items(_bracketed(text, m.end() - 1), strings):
            if kind == 'str':
                modules.add(item)
            elif kind == 'arr':
                first = _nuxt_items(item, strings)
                if first and first[0][0] == 'str':
                    modules.add(first[0][1])
    modules = {re.sub(r'/(?:module|nuxt)$', '', mod) if mod.startswith('@') and
               mod.count('/') > 1 else mod for mod in modules} | modules

    component_dirs: List[Tuple[str, str, bool]] = []
    for m in re.finditer(r'\bcomponents\s*:\s*([\[{])', text):
        body = _bracketed(text, m.start(1))
        if m.group(1) == '{':
            dirs = re.search(r'\bdirs\s*:\s*\[', body)
            if dirs is None:
                continue   # a module's own `components: {...}` option (PrimeVue)
            body = _bracketed(body, dirs.end() - 1)
        for kind, item in _nuxt_items(body, strings):
            if kind == 'str':
                component_dirs.append((resolve_dir(item), '', True))
            elif kind == 'obj':
                path = re.search(r'\bpath\s*:\s*\x00(\d+)\x00', item)
                if path is None:
                    continue
                prefix = re.search(r'\bprefix\s*:\s*\x00(\d+)\x00', item)
                component_dirs.append((
                    resolve_dir(strings[int(path.group(1))]),
                    strings[int(prefix.group(1))] if prefix else '',
                    re.search(r'\bpathPrefix\s*:\s*false\b', item) is None))
        break
    if not component_dirs:
        base = posixpath.join(src, 'components') if src else 'components'
        component_dirs = [(base + '/islands', '', True), (base + '/global', '', True),
                          (base, '', True)]

    def under(*parts: str) -> str:
        return posixpath.join(*[p for p in parts if p])
    import_dirs = [(under(src, 'composables'), 'app', True), (under(src, 'utils'), 'app', True),
                   (under(root, 'shared', 'utils'), 'shared', True),
                   (under(root, 'shared', 'types'), 'shared', True),
                   (under(root, 'server', 'utils'), 'server', False)]
    if '@pinia/nuxt' in modules:
        import_dirs.append((under(src, 'stores'), 'app', False))

    words = lambda s: s.split()
    functions = {n: f"npm:vue:{n}" for n in words(_NUXT_VUE)}
    functions.update({n: f"npm:nuxt:{n}" for n in words(_NUXT_APP)})
    server = {n: f"npm:h3:{n}" for n in words(_NUXT_H3)}
    server.update({n: f"npm:nitropack:{n}" for n in words(_NUXT_NITRO)})
    components = {n: f"npm:nuxt:{n}" for n in words(_NUXT_COMPONENTS)}
    components.update({n: f"npm:vue-router:{n}" for n in ('RouterLink', 'RouterView')})
    for mod in sorted(modules):
        for pkg, funcs, comps, server_funcs in NUXT_MODULE_IMPORTS.get(mod, ()):
            for n in words(funcs):
                functions.setdefault(n, f"npm:{pkg}:{n}")
            for n in words(comps):
                components.setdefault(n, f"npm:{pkg}:{n}")
            for n in words(server_funcs):
                server.setdefault(n, f"npm:{pkg}:{n}")
    if '@primevue/nuxt-module' in modules:
        pv = re.search(r'\bprimevue\s*:\s*\{', text)
        body = _bracketed(text, pv.end() - 1) if pv else ''
        prefix = ''
        comp = re.search(r'\bcomponents\s*:\s*\{', body)
        if comp:
            cbody = _bracketed(body, comp.end() - 1)
            p = re.search(r'\bprefix\s*:\s*\x00(\d+)\x00', cbody)
            prefix = strings[int(p.group(1))] if p else ''
            inc = re.search(r'\binclude\s*:\s*\[', cbody)
            if inc:
                for kind, item in _nuxt_items(_bracketed(cbody, inc.end() - 1), strings):
                    if kind == 'str':
                        components.setdefault(prefix + item, f"npm:primevue:{item}")
        for n in ('usePrimeVue', 'useToast', 'useConfirm', 'useDialog', 'useStyle'):
            functions.setdefault(n, f"npm:primevue:{n}")
    return NuxtApp(root, src, import_dirs, component_dirs, functions, server, components,
                   vueuse='@vueuse/nuxt' in modules)


# Nuxt apps per worker process, keyed like _JS_ROOTS: filled by js_package_root.
_NUXT_APPS: Dict[Tuple[str, str], Optional[NuxtApp]] = {}


def nuxt_app(target_path: str, rel_path: str) -> Optional[NuxtApp]:
    """The Nuxt app `rel_path` (root-relative file) belongs to, None outside one."""
    root, _ = js_package_root(target_path, posixpath.dirname(rel_path.replace('\\', '/')))
    return _NUXT_APPS.get((target_path, root))


# Form events: `Template::getContent` replaces `//T:{key:Name}` with template Name.
TEMPLATE_PROP_DEFAULT_RE = re.compile(r"""=\s*(['"])([^'"\\$]*)\1\s*;?\s*$""")
TEMPLATE_INCLUDE_RE = re.compile(rb'//T:\{[^:}\n]*:([^}\n]+)\}')


def form_template_name(rel: str) -> Optional[str]:
    """`templates/a/B.js` -> `a/B`: the name `new Template('a/B')` loads, for a `.js` file
    under a directory named `templates` (the nearest one). None for any other file."""
    path = '/' + rel.replace('\\', '/')
    at = path.rfind('/templates/')
    if at < 0 or not path.endswith('.js'):
        return None
    return path[at + len('/templates/'):-len('.js')] or None


def _js_string(node: Optional[ASTNode], code: bytes) -> Optional[str]:
    """Value of a plain string literal (no template substitutions)."""
    if node is None or node[0] not in ('string', 'template_string'):
        return None
    if any(c[0] == 'template_substitution' for c in node[3]):
        return None
    return get_text(node, code)[1:-1]


def _js_name(node: Optional[ASTNode], code: bytes, kinds=_JS_NAME_NODES) -> Optional[str]:
    if node is None:
        return None
    for c in node[3]:
        if c[0] in kinds:
            return get_text(c, code)
    return None


# callees whose literal URL argument is an HTTP request. A member named after a verb
# (`api.get`, `axios.post`) or a callee mentioning fetch/api/http (`$fetch`, `useFetch`,
# `apiFetch`, `useApi`); `navigateTo('/x')` and `router.push('/x')` are neither.
HTTP_VERB_METHODS = frozenset(('get', 'post', 'put', 'patch', 'delete'))
HTTP_CALLEE_RE = re.compile(r'fetch|api|http|axios|request', re.I)
HTTP_DYNAMIC_SEGMENT = '{}'


def _js_url_path(node: ASTNode, code: bytes) -> Optional[str]:
    """The path of a string or template URL, dynamic segments as `{}`: `${base}/posts/${id}?x`
    is `/posts/{}`. A leading substitution is the base URL and dropped; None for an absolute
    URL, a relative one or no literal path at all."""
    if node[0] == 'string':
        text = get_text(node, code)[1:-1]
    elif node[0] == 'template_string':
        parts, pos = [], node[1] + 1
        for c in node[3]:
            if c[0] == 'template_substitution':
                parts.append(code[pos:c[1]].decode('utf-8', 'replace'))
                parts.append('\0')
                pos = c[2]
        parts.append(code[pos:node[2] - 1].decode('utf-8', 'replace'))
        text = ''.join(parts)
    else:
        return None
    text = text.lstrip('\0').split('?', 1)[0].split('#', 1)[0]
    if not text.startswith('/') or text.startswith('//'):
        return None
    segments = [HTTP_DYNAMIC_SEGMENT if '\0' in seg else seg
                for seg in text.split('/') if seg]
    if not segments or any(not re.fullmatch(r'[\w.~:@{}-]+', seg) for seg in segments):
        return None
    return '/' + '/'.join(segments)


class _JSExtractor:
    """Pass 1 for one JS/TS module (or the scripts of one SFC)."""

    def __init__(self, rel: str, code: bytes, fhash: str, indexed_at: str, target_path: str,
                 vue: Optional[VueTemplate] = None):
        self.rel = rel.replace('\\', '/')
        self.vue = vue
        self._tpl_starts = [a for a, _ in vue.spans] if vue else []
        # Options API: member name -> `<file>:default::name`; `components:` name -> binding.
        self.vue_members: Dict[str, str] = {}
        self.vue_components: Dict[str, str] = {}
        self.code = code
        self.fhash = fhash
        self.indexed_at = indexed_at
        self.target_path = target_path
        self.offsets = build_line_offsets(code)
        self.module = 'file:' + self.rel
        self.symbols: List[Symbol] = []
        self.edges: List[RawEdge] = []
        # Top-level name -> ('local', fqn, kind) | ('import', spec_base, imported name).
        self.scope: Dict[str, Tuple[str, Optional[str], str]] = {}
        self.local_fqns: Set[str] = set()
        self._bases: Dict[str, Optional[str]] = {}
        # Nuxt: the app, the file's context, every name it declares anywhere (an
        # undeclared one may be auto-imported), and its exports (name, local binding).
        self.nuxt = nuxt_app(target_path, self.rel)
        self.nuxt_ctx = self.nuxt.context(self.rel) if self.nuxt else 'app'
        self.declared: Set[str] = set()
        # Locals bound once from a call: name -> (callee, destructured member).
        self.results: Dict[str, Tuple[str, Optional[str]]] = {}
        self.exported: List[Tuple[str, int]] = []
        # Index into `edges` -> source offset, to find the calls inside a template value.
        self._edge_at: Dict[int, int] = {}
        # How many times the file binds each name (any scope).
        self.counts: Dict[str, int] = {}
        # Nested functions bound once in the file (`function refresh() {}` in an IIFE):
        # id(declaration node) -> (name, function node), and name -> `<file>:name`.
        self.nested: Dict[int, Tuple[str, ASTNode]] = {}
        self.nested_names: Dict[str, str] = {}
        # `<file>:name` -> `owner::name` when a factory returns the nested function.
        self.nested_moved: Dict[str, str] = {}
        # Nodes another symbol walks (an `Ext.define` config): the current walk skips them.
        self._claimed: Set[int] = set()
        # Locals holding `this` (`var me = this`) -> the (cls, obj) `this` was there.
        self._me: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        self.ext_classes: Set[str] = set()
        # the template name of a `.js` file under a `templates/` dir, None elsewhere.
        self.form_template = form_template_name(self.rel) if vue is None else None

    # -- helpers -------------------------------------------------------------
    def line(self, offset: int) -> int:
        return get_line(offset, self.offsets)

    def text(self, node: ASTNode, limit: int = MAX_JS_EXPRESSION) -> str:
        t = self.code[node[1]:min(node[2], node[1] + limit)].decode('utf-8', errors='replace')
        return ' '.join(t.split())

    def base(self, spec: str) -> Optional[str]:
        if spec not in self._bases:
            self._bases[spec] = js_spec_base(spec, self.rel, self.target_path)
        return self._bases[spec]

    def fqn(self, name: str) -> str:
        return f"{self.rel}:{name}"

    def add_symbol(self, fqn: str, typ: str, node: ASTNode, parent: Optional[str] = None,
                   doc: Optional[str] = None, static: int = 0, abstract: int = 0,
                   visibility: Optional[str] = None) -> None:
        bodies = ('statement_block', 'class_body', 'object')
        body = next((c for c in node[3] if c[0] in bodies), None)
        if body is None and node[3] and node[3][-1][0] in _JS_FUNCTION_VALUES:
            body = next((c for c in node[3][-1][3] if c[0] in bodies), None)
        sig_end = body[1] if body is not None else node[2]
        sig = ' '.join(self.code[node[1]:min(sig_end, node[1] + MAX_ROUTE_SIGNATURE_CHARS)]
                       .decode('utf-8', errors='replace').split()).rstrip('{').strip()
        self.symbols.append(Symbol(
            None, fqn, typ, self.rel, self.line(node[1]), self.line(max(node[1], node[2] - 1)),
            sig, doc, visibility, static, abstract, parent, self.fhash, self.indexed_at))
        self.local_fqns.add(fqn)

    def doc(self, parent: ASTNode, idx: int) -> Optional[str]:
        if idx > 0:
            prev = parent[3][idx - 1]
            if prev[0] == 'comment' and self.code[prev[1]:prev[1] + 3] == b'/**' and \
                    self.line(parent[3][idx][1]) - self.line(prev[2]) <= 1:
                return get_text(prev, self.code)
        return None

    def edge(self, from_fqn: str, node: ASTNode, kind: str, edge_type: str = 'CALLS',
             to_fqn: Optional[str] = None, raw: Optional[str] = None, **kw) -> None:
        self._edge_at[len(self.edges)] = node[1]
        self.edges.append(RawEdge(from_fqn, to_fqn, edge_type,
                                  raw if raw is not None else self.text(node), self.rel,
                                  self.line(node[1]), kind, **kw))

    def in_template(self, offset: int) -> bool:
        i = bisect.bisect_right(self._tpl_starts, offset) - 1
        return i >= 0 and offset < self.vue.spans[i][1]

    # -- declarations --------------------------------------------------------
    @staticmethod
    def _unwrap(stmt: ASTNode) -> Tuple[Optional[ASTNode], bool, bool]:
        """(declaration or default value, exported, is default) of a top-level statement."""
        if stmt[0] != 'export_statement':
            return stmt, False, False
        is_default = any(c[0] == 'default' for c in stmt[3])
        for c in stmt[3]:
            if c[0] not in ('export', 'default', 'comment', ';', 'decorator'):
                return c, True, is_default
        return None, True, is_default

    def collect_scope(self, program: ASTNode) -> None:
        """Imports and top-level names first: calls may precede declarations."""
        code = self.code
        for stmt in program[3]:
            if stmt[0] == 'import_statement':
                self._import(stmt)
                continue
            if stmt[0] == 'export_statement':
                self._exported_names(stmt)
            decl, exported, is_default = self._unwrap(stmt)
            if decl is None:
                continue
            if decl[0] in _JS_FUNCTION_NODES + _JS_CLASS_NODES + (
                    'interface_declaration', 'enum_declaration'):
                name = _js_name(decl, code)
                if name:
                    kind = 'class' if decl[0] in _JS_CLASS_NODES else 'function'
                    self.scope[name] = ('local', self.fqn(name), kind)
            elif decl[0] in ('lexical_declaration', 'variable_declaration'):
                for d in decl[3]:
                    if d[0] == 'variable_declarator':
                        self._declarator_scope(d, exported)

    def _exported_names(self, stmt: ASTNode) -> None:
        """The value names an `export` statement adds (what Nuxt's scan auto-imports)."""
        decl, _, is_default = self._unwrap(stmt)
        line = stmt[1]
        if is_default:
            self.exported.append(('default', line))
        elif decl is not None and decl[0] in _JS_FUNCTION_NODES + _JS_CLASS_NODES + (
                'enum_declaration',):
            name = _js_name(decl, self.code)
            if name:
                self.exported.append((name, line))
        elif decl is not None and decl[0] in ('lexical_declaration', 'variable_declaration'):
            for d in decl[3]:
                if d[0] == 'variable_declarator' and d[3] and d[3][0][0] == 'identifier':
                    self.exported.append((get_text(d[3][0], self.code), line))
        elif decl is not None and decl[0] == 'export_clause':
            for s in decl[3]:
                ids = [get_text(x, self.code).strip('\'"') for x in s[3]
                       if x[0] in ('identifier', 'string')] if s[0] == 'export_specifier' else []
                if ids and ids[-1] != 'default':
                    self.exported.append((ids[-1], line))

    def _import(self, stmt: ASTNode) -> None:
        source = next((c for c in stmt[3] if c[0] == 'string'), None)
        spec = _js_string(source, self.code)
        if spec is None:
            return
        base = self.base(spec)
        self.edge(self.module, stmt, 'js_module', 'INCLUDES', scope_class=base)
        clause = next((c for c in stmt[3] if c[0] == 'import_clause'), None)
        if clause is None:
            return
        for c in clause[3]:
            if c[0] == 'identifier':
                self.scope[get_text(c, self.code)] = ('import', base, 'default')
            elif c[0] == 'namespace_import':
                name = _js_name(c, self.code, ('identifier',))
                if name:
                    self.scope[name] = ('import', base, '*')
            elif c[0] == 'named_imports':
                for spec_node in c[3]:
                    if spec_node[0] != 'import_specifier':
                        continue
                    ids = [get_text(x, self.code) for x in spec_node[3]
                           if x[0] in ('identifier', 'string')]
                    if ids:
                        imported = ids[0].strip('\'"')
                        self.scope[ids[-1]] = ('import', base, imported)

    def _require(self, value: Optional[ASTNode]) -> Optional[str]:
        """Spec of `require('x')`, else None."""
        if value is None or value[0] != 'call_expression' or not value[3]:
            return None
        fn = value[3][0]
        if fn[0] != 'identifier' or get_text(fn, self.code) != 'require':
            return None
        args = value[3][-1]
        return _js_string(next((a for a in args[3] if a[0] in ('string', 'template_string')),
                               None), self.code)

    @staticmethod
    def _declarator_parts(d: ASTNode) -> Tuple[Optional[ASTNode], Optional[ASTNode]]:
        name = d[3][0] if d[3] else None
        eq = next((i for i, c in enumerate(d[3]) if c[0] == '='), None)
        value = d[3][eq + 1] if eq is not None and eq + 1 < len(d[3]) else None
        return name, value

    def _declarator_scope(self, d: ASTNode, exported: bool) -> None:
        name_node, value = self._declarator_parts(d)
        if name_node is None:
            return
        spec = self._require(value)
        if spec is not None:
            base = self.base(spec)
            if name_node[0] == 'identifier':
                self.scope[get_text(name_node, self.code)] = ('import', base, '*')
            elif name_node[0] == 'object_pattern':
                for p in name_node[3]:
                    if p[0] == 'shorthand_property_identifier_pattern':
                        n = get_text(p, self.code)
                        self.scope[n] = ('import', base, n)
                    elif p[0] == 'pair_pattern' and len(p[3]) >= 3:
                        self.scope[get_text(p[3][-1], self.code)] = (
                            'import', base, get_text(p[3][0], self.code))
            return
        if name_node[0] != 'identifier':
            return
        name = get_text(name_node, self.code)
        vt = value[0] if value is not None else None
        if vt in _JS_FUNCTION_VALUES:
            self.scope[name] = ('local', self.fqn(name), 'function')
        elif vt in _JS_CLASS_VALUES:
            self.scope[name] = ('local', self.fqn(name), 'class')
        elif vt == 'object':
            self.scope[name] = ('local', self.fqn(name), 'object')
        elif exported:
            self.scope[name] = ('local', self.fqn(name), 'value')

    def declarations(self, program: ASTNode) -> None:
        template: List[ASTNode] = []
        for idx, stmt in enumerate(program[3]):
            if stmt[0] == 'import_statement':
                continue
            if self.vue is not None and self.in_template(stmt[1]):
                template.append(stmt)   # after the script: Options API members first
                continue
            if stmt[0] == 'export_statement':
                self._export_clause(stmt)
            decl, exported, is_default = self._unwrap(stmt)
            if decl is None:
                continue
            doc = self.doc(program, idx)
            t = decl[0]
            if t in _JS_FUNCTION_NODES or t in _JS_CLASS_NODES or (
                    is_default and (t in _JS_FUNCTION_VALUES or t in _JS_CLASS_VALUES)):
                name = _js_name(decl, self.code) if t != 'arrow_function' else None
                fqn = self.fqn(name or 'default')
                if is_default and name:
                    self._export_row('default', fqn, stmt)
                if t in _JS_CLASS_NODES or t in _JS_CLASS_VALUES:
                    self._class(decl, fqn, doc)
                else:
                    self.add_symbol(fqn, 'function', decl, doc=doc)
                    self._factory(decl, fqn)
            elif t in ('interface_declaration', 'enum_declaration'):
                name = _js_name(decl, self.code)
                if name:
                    self.add_symbol(self.fqn(name), 'interface' if t[0] == 'i' else 'enum',
                                    decl, doc=doc)
            elif t in ('lexical_declaration', 'variable_declaration'):
                for d in decl[3]:
                    if d[0] == 'variable_declarator':
                        self._declarator(d, exported, doc)
            elif is_default:
                if t == 'identifier':
                    entry = self.scope.get(get_text(decl, self.code))
                    if entry and entry[0] == 'local':
                        self._export_row('default', entry[1], stmt)
                    elif entry:
                        self._reexport_row('default', entry[1], entry[2], stmt)
                    continue
                fqn = self.fqn('default')
                self.add_symbol(fqn, 'constant', decl, doc=doc)
                options = self._component_options(decl)
                if options is not None:
                    self._component(options, fqn)
                    if t != 'object':   # defineComponent({...}): the call itself
                        self.walk(decl[3][0], fqn, None, None)
                elif t == 'object':
                    self._object_members(decl, fqn)
                else:
                    self.walk(decl, fqn, None, None)
            elif t == 'expression_statement' or t not in ('type_alias_declaration',
                                                          'ambient_declaration'):
                self.walk(decl, self.module, None, None)
        for stmt in template:
            self.walk(stmt, self.module, None, None)

    def _export_row(self, name: str, local_fqn: str, node: ASTNode) -> None:
        self.edges.append(RawEdge(self.fqn(name), local_fqn, 'EXTENDS', None, self.rel,
                                  self.line(node[1]), 'binding', method_name='js_export',
                                  scope_class=self.fqn(name)))

    def _reexport_row(self, name: str, base: Optional[str], imported: str,
                      node: ASTNode) -> None:
        if base is None:
            return
        self.edges.append(RawEdge(self.fqn(name), f"{base}|{imported}", 'EXTENDS', None,
                                  self.rel, self.line(node[1]), 'binding',
                                  method_name='js_reexport', scope_class=self.fqn(name)))

    def _export_clause(self, stmt: ASTNode) -> None:
        """`export { a as b }`, `export { x } from './y'`, `export * from './y'`."""
        source = next((c for c in stmt[3] if c[0] == 'string'), None)
        spec = _js_string(source, self.code)
        base = self.base(spec) if spec is not None else None
        if spec is not None:
            self.edge(self.module, stmt, 'js_module', 'INCLUDES', scope_class=base)
        for c in stmt[3]:
            if c[0] == '*' and spec is not None:
                self._reexport_row('*', base, '*', stmt)
            elif c[0] == 'namespace_export' and spec is not None:
                name = _js_name(c, self.code, ('identifier', 'string'))
                if name:
                    self._reexport_row(name.strip('\'"'), base, '*', stmt)
            elif c[0] == 'export_clause':
                for s in c[3]:
                    if s[0] != 'export_specifier':
                        continue
                    ids = [get_text(x, self.code).strip('\'"') for x in s[3]
                           if x[0] in ('identifier', 'string')]
                    if not ids:
                        continue
                    local, exported = ids[0], ids[-1]
                    if spec is not None:
                        self._reexport_row(exported, base, local, stmt)
                        continue
                    entry = self.scope.get(local)
                    if entry and entry[0] == 'local' and exported != local:
                        self._export_row(exported, entry[1], stmt)
                    elif entry and entry[0] == 'import':
                        self._reexport_row(exported, entry[1], entry[2], stmt)

    def _declarator(self, d: ASTNode, exported: bool, doc: Optional[str]) -> None:
        name_node, value = self._declarator_parts(d)
        if name_node is None or name_node[0] != 'identifier' or self._require(value) is not None:
            if value is not None and self._require(value) is None:
                self.walk(value, self.module, None, None)
            return
        name = get_text(name_node, self.code)
        fqn = self.fqn(name)
        vt = value[0] if value is not None else None
        if vt in _JS_FUNCTION_VALUES:
            self.add_symbol(fqn, 'function', d, doc=doc)
            self._factory(value, fqn)
        elif vt in _JS_CLASS_VALUES:
            self._class(value, fqn, doc)
        elif vt == 'object':
            self.add_symbol(fqn, 'constant', d, doc=doc)
            self._object_members(value, fqn)
        elif exported:
            self.add_symbol(fqn, 'constant', d, doc=doc)
            if vt == 'call_expression' and value[3] and value[3][0][0] == 'identifier' and \
                    get_text(value[3][0], self.code) == 'defineStore':
                self._store(value, fqn)
            elif value is not None:
                self.walk(value, fqn, None, None)
        elif value is not None:
            self.walk(value, self.module, None, None)

    def _object_members(self, obj: ASTNode, owner: str) -> None:
        """Function-valued properties of an object literal as `owner::name` methods."""
        for m in obj[3]:
            if m[0] == 'method_definition':
                name = _js_name(m, self.code, _JS_MEMBER_NAMES)
                if name:
                    self.add_symbol(f"{owner}::{name}", 'method', m, parent=owner)
                    self.walk(m, f"{owner}::{name}", None, owner)
            elif m[0] == 'pair' and len(m[3]) >= 3 and m[3][-1][0] in _JS_FUNCTION_VALUES:
                key = m[3][0]
                if key[0] in ('property_identifier', 'identifier', 'string'):
                    name = get_text(key, self.code).strip('\'"')
                    self.add_symbol(f"{owner}::{name}", 'method', m, parent=owner)
                    self.walk(m[3][-1], f"{owner}::{name}", None, owner)
                else:
                    self.walk(m, owner, None, owner)
            else:
                self.walk(m, owner, None, owner)

    def _functions_of(self, obj: ASTNode, inner: Dict[str, Tuple[ASTNode, ASTNode]]
                      ) -> List[Tuple[str, ASTNode, ASTNode]]:
        """(name, symbol node, function node) of an object literal's function members:
        `m() {}`, `m: () => {}`, and `m` / `m: f` naming one of the `inner` functions."""
        out: List[Tuple[str, ASTNode, ASTNode]] = []
        seen: Set[int] = set()
        for m in obj[3]:
            name = self._member_key(m)
            hit: Optional[Tuple[ASTNode, ASTNode]] = None
            if m[0] == 'shorthand_property_identifier':
                hit = inner.get(name or '')
            elif m[0] == 'method_definition':
                hit = (m, m)
            elif m[0] == 'pair' and len(m[3]) >= 3:
                v = m[3][-1]
                if v[0] in _JS_FUNCTION_VALUES:
                    hit = (m, v)
                elif v[0] == 'identifier':
                    hit = inner.get(get_text(v, self.code))
            if name and hit is not None and id(hit[1]) not in seen:
                seen.add(id(hit[1]))
                out.append((name, hit[0], hit[1]))
        return out

    def _returned_functions(self, fn: ASTNode) -> List[Tuple[str, ASTNode, ASTNode]]:
        """The functions a factory returns in an object literal: `return { save }` after
        `const save = () => ...` in its body, or `() => ({ save() {} })`."""
        body = fn[3][-1] if fn[3] else None
        if body is None:
            return []
        if body[0] == 'parenthesized_expression':
            obj = next((c for c in body[3] if c[0] == 'object'), None)
            return self._functions_of(obj, {}) if obj is not None else []
        if body[0] != 'statement_block':
            return []
        inner: Dict[str, Tuple[ASTNode, ASTNode]] = {}
        ret: Optional[ASTNode] = None
        for st in body[3]:
            if st[0] in _JS_FUNCTION_NODES:
                name = _js_name(st, self.code)
                if name:
                    inner[name] = (st, st)
            elif st[0] in ('lexical_declaration', 'variable_declaration'):
                for d in st[3]:
                    if d[0] != 'variable_declarator':
                        continue
                    name_node, value = self._declarator_parts(d)
                    if name_node is not None and name_node[0] == 'identifier' and \
                            value is not None and value[0] in _JS_FUNCTION_VALUES:
                        inner[get_text(name_node, self.code)] = (d, value)
            elif st[0] == 'return_statement':
                ret = st
        if ret is None:
            return []
        value = next((c for c in ret[3] if c[0] not in ('return', ';')), None)
        while value is not None and value[0] == 'parenthesized_expression':
            value = next((c for c in value[3] if c[0] not in ('(', ')')), None)
        return self._functions_of(value, inner) if value is not None and \
            value[0] == 'object' else []

    def _members(self, owner: str, found: List[Tuple[str, ASTNode, ASTNode]]
                 ) -> List[Tuple[ASTNode, str]]:
        """`owner::name` methods for `found`; (function node, fqn) of the new ones."""
        out: List[Tuple[ASTNode, str]] = []
        for name, sym_node, fn_node in found:
            fqn = f"{owner}::{name}"
            nested = self.nested.pop(id(sym_node), None)
            if nested is not None:   # its calls in the factory reach the member
                self.nested_moved[self.fqn(nested[0])] = fqn
            if fqn not in self.local_fqns:
                self.add_symbol(fqn, 'method', sym_node, parent=owner)
                out.append((fn_node, fqn))
        return out

    def _factory(self, fn: ASTNode, owner: str) -> None:
        """
        Walk a top-level function as `owner`, except the functions it returns in an object
        literal (a composable's `return { formatCurrency }`, a setup store's actions):
        those are `owner::name` methods, so `const { formatCurrency } = useFormat()` and
        `store.save()` have a target, and their calls come from them.
        """
        members = self._members(owner, self._returned_functions(fn))
        self.walk(fn, owner, None, None, skip={id(n) for n, _ in members})
        for node, fqn in members:
            # `this` in a returned object's method (an Alpine component) is that object.
            this = owner if node[0] in ('method_definition', 'function_expression',
                                        'function') else None
            self.walk(node, fqn, None, this)

    def _store(self, call: ASTNode, owner: str) -> None:
        """Pinia `defineStore(id, setup)` / `defineStore(id, { getters, actions })`: the
        setup's returned functions or the option store's getters and actions are
        `owner::name` methods; `this.m()` in an action reaches its sibling."""
        args = call[3][-1] if call[3][-1][0] == 'arguments' else ('arguments', 0, 0, [])
        setups = [a for a in args[3] if a[0] in _JS_FUNCTION_VALUES]
        found: List[Tuple[str, ASTNode, ASTNode]] = []
        for a in args[3]:
            if a[0] != 'object':
                continue
            for m in a[3]:
                v = m[3][-1] if m[0] == 'pair' and m[3] else None
                if self._member_key(m) in ('getters', 'actions') and v is not None and \
                        v[0] == 'object':
                    found.extend(self._functions_of(v, {}))
        members = self._members(owner, found)
        skip = {id(n) for n, _ in members} | {id(a) for a in setups}
        self.walk(call, owner, None, owner, skip=skip)
        for node, fqn in members:
            self.walk(node, fqn, None, owner)
        for a in setups:
            self._factory(a, owner)

    def _component_options(self, node: ASTNode) -> Optional[ASTNode]:
        """The options object of `export default {...}` / `defineComponent({...})` when it
        has Options API keys (methods, computed, data, ...), else None."""
        obj = node
        if node[0] == 'call_expression' and node[3] and node[3][-1][0] == 'arguments':
            obj = next((a for a in node[3][-1][3] if a[0] == 'object'), None)
        if obj is None or obj[0] != 'object':
            return None
        keys = {self._member_key(m) for m in obj[3]}
        return obj if keys & VUE_OPTION_KEYS else None

    def _member_key(self, m: ASTNode) -> Optional[str]:
        if m[0] in ('method_definition', 'pair') and m[3]:
            key = m[3][0] if m[0] == 'pair' else next(
                (c for c in m[3] if c[0] in _JS_MEMBER_NAMES + ('string',)), None)
            if key is not None and key[0] in _JS_MEMBER_NAMES + ('string',):
                return get_text(key, self.code).strip('\'"')
        if m[0] == 'shorthand_property_identifier':
            return get_text(m, self.code)
        return None

    def _component(self, obj: ASTNode, owner: str) -> None:
        """
        Options API: hooks, `data()`/`setup()` and every `methods`/`computed` member become
        `owner::name` methods first, so `this.m()` in any of them -- and `m()` in the
        template -- finds its target; then their bodies are walked with `this` = owner.
        """
        bodies: List[Tuple[ASTNode, str]] = []

        def member(m: ASTNode, name: str) -> None:
            fqn = f"{owner}::{name}"
            if fqn in self.local_fqns:
                return
            self.add_symbol(fqn, 'method', m, parent=owner)
            self.vue_members.setdefault(name, fqn)
            bodies.append((m, fqn))

        rest: List[ASTNode] = []
        for m in obj[3]:
            key = self._member_key(m)
            value = m[3][-1] if m[0] == 'pair' and m[3] else None
            if m[0] == 'method_definition' and key:
                member(m, key)
            elif key in VUE_MEMBER_GROUPS and value is not None and value[0] == 'object':
                for inner in value[3]:
                    name = self._member_key(inner)
                    iv = inner[3][-1] if inner[0] == 'pair' and inner[3] else None
                    if name and (inner[0] == 'method_definition' or (
                            iv is not None and iv[0] in _JS_FUNCTION_VALUES + ('object',))):
                        member(inner, name)   # a computed { get, set } object too
                    elif inner[0] not in ('{', '}', ',', 'comment'):
                        rest.append(inner)
            elif key == 'components' and value is not None and value[0] == 'object':
                for inner in value[3]:
                    if inner[0] == 'shorthand_property_identifier':
                        n = get_text(inner, self.code)
                        self.vue_components[n] = n
                    elif inner[0] == 'pair' and inner[3] and inner[3][-1][0] == 'identifier':
                        self.vue_components[self._member_key(inner) or ''] = \
                            get_text(inner[3][-1], self.code)
            elif key and value is not None and value[0] in _JS_FUNCTION_VALUES:
                member(m, key)   # data: function () {...}
            elif m[0] not in ('{', '}', ',', 'comment'):
                rest.append(m)
        for node, fqn in bodies:
            self.walk(node, fqn, None, owner)
        for node in rest:
            self.walk(node, owner, None, owner)

    def template_refs(self) -> None:
        """Handler names (`@click="save"`) as calls, and component tags as INCLUDES."""
        if self.vue is None:
            return
        for start, stop in self.vue.handlers:
            path = ''.join(self.code[start:stop].decode('utf-8', errors='replace').split())
            head, _, prop = path.partition('.')
            node = ('identifier', start, stop, [])
            if head == 'this' or '.' in prop:
                self.edge(self.module, node, 'dynamic', 'DYNAMIC_UNRESOLVED',
                          method_name=prop.rpartition('.')[2] or None)
            else:
                self._ref(self.module, node, head, prop or None)
        tag_edges: List[RawEdge] = []
        for name, start, stop in self.vue.tags:
            pascal = ''.join(w[:1].upper() + w[1:] for w in name.split('-'))
            binding = self.vue_components.get(name) or self.vue_components.get(pascal) or (
                name if name in self.scope else pascal)
            entry = self.scope.get(binding)
            node = ('identifier', start, stop, [])
            raw = f"<{name}>"
            if entry is not None and entry[0] == 'import':
                self.edge(self.module, node, 'js_component', 'INCLUDES', raw=raw,
                          scope_class=entry[1], via_method=entry[2])
            elif entry is not None:
                self.edge(self.module, node, 'js_direct', 'INCLUDES', to_fqn=entry[1], raw=raw)
            elif self.nuxt is not None:
                lazy = pascal[4:] if pascal.startswith('Lazy') and pascal[4:5].isupper() else None
                external = self.nuxt.components.get(pascal) or (
                    self.nuxt.components.get(lazy) if lazy else None)
                self.edge(self.module, node, 'js_auto_component', 'INCLUDES', raw=raw,
                          to_fqn=external, scope_class=f"nuxt:{self.nuxt.root}|component",
                          via_method=pascal, prop_name=lazy)
            else:
                # Registered globally (app.component): not knowable here.
                self.edge(self.module, node, 'dynamic', 'DYNAMIC_UNRESOLVED', raw=raw)
            tag_edges.append(self.edges[-1])
        for tag, event, start, stop in self.vue.listeners:
            if tag_edges[tag].kind == 'dynamic':
                continue
            for i, at in self._edge_at.items():
                e = self.edges[i]
                if start <= at < stop and e.kind not in ('dynamic', 'http'):
                    self.edges.append(RawEdge(
                        self.module, json.dumps([event] + _js_edge_spec(e)), 'EXTENDS', None,
                        self.rel, self.line(start), 'binding', method_name='vue_listener',
                        scope_class=json.dumps(_js_edge_spec(tag_edges[tag]))))

    def _class(self, node: ASTNode, fqn: str, doc: Optional[str]) -> None:
        self.add_symbol(fqn, 'class', node, doc=doc,
                        abstract=int(node[0] == 'abstract_class_declaration'))
        heritage = next((c for c in node[3] if c[0] == 'class_heritage'), None)
        if heritage is not None:
            self._heritage(heritage, fqn)
        body = next((c for c in node[3] if c[0] == 'class_body'), None)
        if body is None:
            return
        implemented = {_js_name(m, self.code, _JS_MEMBER_NAMES) for m in body[3]
                       if m[0] == 'method_definition'}
        for idx, m in enumerate(body[3]):
            t = m[0]
            value = m[3][-1] if m[3] else None
            is_method = t in ('method_definition', 'abstract_method_signature', 'method_signature')
            is_field_fn = t in ('field_definition', 'public_field_definition') and \
                value is not None and value[0] in _JS_FUNCTION_VALUES
            if not (is_method or is_field_fn):
                if t in ('field_definition', 'public_field_definition', 'class_static_block'):
                    self.walk(m, fqn, fqn, None)
                continue
            name = _js_name(m, self.code, _JS_MEMBER_NAMES)
            if not name:
                continue
            words = {get_text(c, self.code) for c in m[3]
                     if c[0] in ('static', 'accessibility_modifier', 'abstract')}
            visibility = next((v for v in ('private', 'protected', 'public') if v in words),
                              'private' if name.startswith('#') else None)
            mfqn = f"{fqn}::{name}"
            if (t == 'method_signature' and name in implemented) or mfqn in self.local_fqns:
                continue   # TS overload signatures; a getter and its setter
            self.add_symbol(mfqn, 'method', m, parent=fqn, doc=self.doc(body, idx),
                            static=int('static' in words),
                            abstract=int(t == 'abstract_method_signature' or 'abstract' in words),
                            visibility=visibility)
            self.walk(m, mfqn, fqn, None)

    def _heritage(self, heritage: ASTNode, cls: str) -> None:
        clauses = [c for c in heritage[3] if c[0] in ('extends_clause', 'implements_clause')]
        if not clauses:   # JavaScript: `extends <expression>`
            clauses = [('extends_clause', heritage[1], heritage[2], heritage[3])]
        for clause in clauses:
            edge_type = 'EXTENDS' if clause[0] == 'extends_clause' else 'IMPLEMENTS'
            for c in clause[3]:
                if c[0] in ('identifier', 'type_identifier', 'member_expression',
                            'nested_type_identifier', 'generic_type'):
                    target = c[3][0] if c[0] == 'generic_type' and c[3] else c
                    self._class_ref(cls, target, clause, edge_type)

    def _class_ref(self, cls: str, target: ASTNode, node: ASTNode, edge_type: str) -> None:
        name = get_text(target, self.code)
        head, _, member = name.partition('.')
        entry = self.scope.get(head)
        kw = dict(current_class=cls, method_name=name)
        if entry and entry[0] == 'local' and not member:
            self.edge(cls, node, 'js_extends', edge_type, to_fqn=entry[1], **kw)
        elif entry and entry[0] == 'import':
            imported, prop = (member, None) if entry[2] == '*' and member else (entry[2], member or None)
            self.edge(cls, node, 'js_extends', edge_type, scope_class=entry[1],
                      via_method=imported, prop_name=prop, **kw)
        elif head in JS_GLOBALS and not member:
            self.edge(cls, node, 'js_extends', edge_type, to_fqn=f"js:{name}", **kw)
        else:
            self.edge(cls, node, 'js_extends', edge_type, **kw)

    # -- call sites ----------------------------------------------------------
    def walk(self, node: ASTNode, from_fqn: str, cls: Optional[str], obj: Optional[str],
             top: bool = True, skip: Optional[Set[int]] = None, keep_me: bool = False) -> None:
        """Every call, `new` and dynamic import under `node`, attributed to `from_fqn`.
        `cls`/`obj` say what `this` is; a nested non-arrow function rebinds it. Nodes
        whose id() is in `skip` are walked separately, as their own symbols; so are the
        nested functions of `self.nested` (`<file>:name`), after this walk, keeping its
        `var me = this` locals (`keep_me`)."""
        saved = self._me
        if not keep_me:
            self._me = {}
        deferred: List[Tuple[ASTNode, str, Optional[str], Optional[str]]] = []
        stack = [(node, cls, obj, top)]
        try:
            while stack:
                n, c, o, is_top = stack.pop()
                if (skip and id(n) in skip) or id(n) in self._claimed:
                    continue
                if not is_top and id(n) in self.nested:
                    name, fn = self.nested.pop(id(n))
                    fqn = self.fqn(name)
                    if fqn not in self.local_fqns:
                        self.add_symbol(fqn, 'function', n)
                        reset = fn[0] in _JS_SCOPE_RESET
                        deferred.append((fn, fqn, None if reset else c, None if reset else o))
                        continue
                t = n[0]
                if not is_top and t in _JS_SCOPE_RESET:
                    c, o = None, None
                if t == 'call_expression':
                    self.call(n, from_fqn, c, o)
                elif t == 'new_expression':
                    self.new(n, from_fqn)
                elif t in ('class_declaration', 'class') and not is_top:
                    c, o = None, None
                elif t == 'variable_declarator' and len(n[3]) >= 3 and n[3][0][0] == 'identifier' \
                        and n[3][-1][0] == 'this' and (c is not None or o is not None):
                    self._me[get_text(n[3][0], self.code)] = (c, o)
                elif t == 'pair' and len(n[3]) >= 3 and n[3][-1][0] == 'string':
                    self._xtype(n, from_fqn)
                for ch in reversed(n[3]):
                    stack.append((ch, c, o, False))
            for fn, fqn, c, o in deferred:
                self.walk(fn, fqn, c, o, keep_me=True)
        finally:
            self._me = saved

    def _xtype(self, pair: ASTNode, from_fqn: str) -> None:
        """ExtJS `xtype: 'x'` / `ptype: 'x'` in a config: the class aliased `widget.x` /
        `plugin.x` (pass 2 drops it when no `Ext.define` has that alias)."""
        key = pair[3][0]
        if key[0] not in ('property_identifier', 'string'):
            return
        prefix = EXT_TYPE_KEYS.get(get_text(key, self.code).strip('\'"'))
        value = _js_string(pair[3][-1], self.code) if prefix else None
        if value:
            self.edge(from_fqn, pair, 'js_ext_xtype', 'INCLUDES', via_method=prefix + value)

    def call(self, node: ASTNode, from_fqn: str, cls: Optional[str], obj: Optional[str]) -> None:
        self._call(node, from_fqn, cls, obj)
        if node[3]:
            self._http(node, from_fqn)
            if self.form_template is not None:
                self._form_event(node, from_fqn)

    def _form_event(self, node: ASTNode, from_fqn: str) -> None:
        """a call in a form template whose first argument is `{source: 'form', event: ...}`
        (`doAjax`) is a kind 'form_event' edge; pass 2 points it at the
        `handleRequest` of the forms rendering the template."""
        args = node[3][-1]
        if args[0] != 'arguments':
            return
        first = next((a for a in args[3] if a[0] not in ('(', ')', ',', 'comment')), None)
        if first is None or first[0] != 'object':
            return
        keys: Dict[str, ASTNode] = {}
        for pair in first[3]:
            if pair[0] == 'pair' and pair[3]:
                keys[get_text(pair[3][0], self.code).strip('\'"')] = pair[3][-1]
        if 'event' not in keys or 'widget' in keys or \
                _js_string(keys.get('source'), self.code) != 'form':
            return
        self.edge(from_fqn, node, 'form_event', scope_class=self.form_template,
                  method_name=_js_string(keys['event'], self.code))

    def _http(self, node: ASTNode, from_fqn: str) -> None:
        """an HTTP client call with a literal or template URL path as its first argument
        (`$fetch('/api/x')`, `api.post(`/v1/x/${id}`)`, `useApi('/x', { method: 'POST' })`)
        is a kind 'http' edge; pass 2 matches the path and verb against `route:` symbols."""
        fn, args = self._callee(node), node[3][-1]
        if args[0] != 'arguments':
            return
        callee = self.text(fn, 200)
        member = callee.rpartition('.')[2].lower() if fn[0] == 'member_expression' else ''
        if member not in HTTP_VERB_METHODS and not HTTP_CALLEE_RE.search(callee):
            return
        values = [a for a in args[3] if a[0] not in ('(', ')', ',', 'comment')]
        path = _js_url_path(values[0], self.code) if values else None
        if path is None:
            return
        verb = member.upper() if member in HTTP_VERB_METHODS else None
        if verb is None:
            verb = 'GET'
            for opt in values[1:]:
                if opt[0] != 'object':
                    continue
                for pair in opt[3]:
                    if pair[0] == 'pair' and pair[3] and \
                            get_text(pair[3][0], self.code).strip('\'"') == 'method':
                        value = _js_string(pair[3][-1], self.code)
                        verb = value.upper() if value else None   # `method: m` -- any verb
        self.edge(from_fqn, node, 'http', 'ROUTE', method_name=verb, scope_class=path)

    @staticmethod
    def _callee(node: ASTNode) -> ASTNode:
        """The function of a call. tree-sitter-typescript reads `await f<T>(x)` as a call
        of `await f`; the awaited expression is the callee."""
        fn = node[3][0]
        if fn[0] == 'await_expression' and fn[3] and len(node[3]) > 2:
            return fn[3][-1]
        return fn

    def _call(self, node: ASTNode, from_fqn: str, cls: Optional[str], obj: Optional[str]) -> None:
        if not node[3]:
            return
        fn = self._callee(node)
        code = self.code
        if self.vue is not None and ''.join(get_text(fn, code).split()) in VUE_EMIT_CALLS:
            args = next((a for a in node[3][-1][3] if a[0] not in ('(', 'comment')), None)
            event = _js_string(args, code)
            if event:
                self.edge(from_fqn, node, 'js_emit', scope_class=self.rel, via_method=event)
        if fn[0] == 'import':   # import('./x')
            args = node[3][-1]
            spec = _js_string(next((a for a in args[3] if a[0] in ('string', 'template_string')),
                                   None), code)
            self.edge(from_fqn, node, 'js_module', 'INCLUDES',
                      scope_class=self.base(spec) if spec is not None else None)
            return
        if fn[0] == 'identifier':
            name = get_text(fn, code)
            if name == 'require':
                spec = self._require(node)
                if spec is not None:
                    self.edge(from_fqn, node, 'js_module', 'INCLUDES', scope_class=self.base(spec))
                return
            self._ref(from_fqn, node, name, None)
            return
        if fn[0] != 'member_expression' or not fn[3]:
            self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED')
            return
        target, prop_node = fn[3][0], fn[3][-1]
        if prop_node[0] not in _JS_MEMBER_NAMES:
            self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED')
            return
        prop = get_text(prop_node, code)
        tt = target[0]
        if tt == 'identifier' and get_text(target, code) == 'Ext' and self._undeclared('Ext') \
                and prop in ('define', 'create') and node[3][-1][0] == 'arguments':
            args = [a for a in node[3][-1][3] if a[0] not in ('(', ')', ',', 'comment')]
            name = _js_string(args[0], code) if args else None
            if name and prop == 'create':
                self.edge(from_fqn, node, 'js_ext_new', via_method=name, method_name='create')
                return
            if name and len(args) > 1 and args[1][0] == 'object' and \
                    self.fqn(name) not in self.local_fqns:
                self.edge(from_fqn, node, 'js_direct', to_fqn='js:Ext::define')
                self._ext_define(node, name, args[1])
                return
        if tt == 'this':
            self._this_call(from_fqn, node, prop, cls, obj)
        elif tt == 'super':
            if cls is not None:
                self.edge(from_fqn, node, 'js_super', current_class=cls, method_name=prop)
            else:
                self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED', method_name=prop)
        elif tt == 'identifier':
            name = get_text(target, code)
            if name in self._me and name not in self.scope:   # `var me = this; me.m()`
                self._this_call(from_fqn, node, prop, *self._me[name])
            else:
                self._ref(from_fqn, node, name, prop)
        elif tt == 'call_expression' and target[3] and target[3][0][0] == 'identifier' and \
                target[3][-1][0] == 'arguments':   # useToast().add()
            self._result_call(from_fqn, node, get_text(target[3][0], code), prop)
        else:
            path = self._dotted(target)
            if path is not None and self.nuxt is None and self._undeclared(path.split('.')[0]):
                # `Ext.Msg.alert()`, `App.util.Format.date()`: an ExtJS class or a global.
                self.edge(from_fqn, node, 'js_global', via_method=path, prop_name=prop,
                          method_name=prop)
            else:
                self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED', method_name=prop)

    def _undeclared(self, name: str) -> bool:
        """Bound nowhere in the file and not a runtime global: a global of another script."""
        return name not in self.scope and name not in self.counts and name not in JS_GLOBALS

    def _dotted(self, node: ASTNode) -> Optional[str]:
        """`a.b.c` for a member chain of plain names, else None."""
        parts: List[str] = []
        while node[0] == 'member_expression' and len(node[3]) >= 2 and \
                node[3][-1][0] in _JS_MEMBER_NAMES:
            parts.append(get_text(node[3][-1], self.code))
            node = node[3][0]
        if node[0] != 'identifier':
            return None
        parts.append(get_text(node, self.code))
        return '.'.join(reversed(parts))

    def _this_call(self, from_fqn: str, node: ASTNode, prop: str, cls: Optional[str],
                   obj: Optional[str]) -> None:
        if cls is not None and prop == 'callParent' and cls in self.ext_classes:
            # ExtJS: the parent's method of the same name.
            method = from_fqn[len(cls) + 2:] if from_fqn.startswith(cls + '::') else ''
            if method:
                self.edge(from_fqn, node, 'js_super', current_class=cls, method_name=method)
            else:
                self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED', method_name=prop)
        elif cls is not None:
            self.edge(from_fqn, node, 'js_this', current_class=cls, method_name=prop)
        elif obj is not None and f"{obj}::{prop}" in self.local_fqns:
            self.edge(from_fqn, node, 'js_direct', to_fqn=f"{obj}::{prop}")
        else:
            self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED', method_name=prop)

    def _ext_define(self, call: ASTNode, name: str, config: ASTNode) -> None:
        """
        ExtJS `Ext.define('App.view.X', {...})`: the class `<file>:App.view.X`, its
        function members as methods (`statics` ones static), `extend:` as EXTENDS and its
        names (`alias`, `xtype`, `alternateClassName`) as bindings. The config is walked
        here, with `this` the class, and claimed so the enclosing walk skips it.
        """
        fqn = self.fqn(name)
        self._claimed.add(id(config))
        self.add_symbol(fqn, 'class', ('call_expression', call[1], call[2], [config]))
        self.ext_classes.add(fqn)
        line = self.line(call[1])

        def bind(kind: str, key: str) -> None:
            self.edges.append(RawEdge(self.module, fqn, 'EXTENDS', None, self.rel, line,
                                      'binding', method_name=kind, scope_class=key))

        def strings(v: ASTNode) -> List[str]:
            items = v[3] if v[0] == 'array' else [v]
            return [s for s in (_js_string(i, self.code) for i in items if i[0] == 'string') if s]

        bind('ext_class', name)
        rest: List[ASTNode] = []
        for m in config[3]:
            key = self._member_key(m)
            value = m[3][-1] if m[0] == 'pair' and m[3] else None
            if key == 'extend' and value is not None and _js_string(value, self.code):
                parent = _js_string(value, self.code)
                self.edge(fqn, m, 'js_extends', 'EXTENDS', scope_class=EXT_CLASS_SCOPE,
                          via_method=parent, current_class=fqn, method_name=parent)
            elif key in ('alias', 'xtype', 'alternateClassName') and value is not None:
                for s in strings(value):
                    if key == 'alternateClassName':
                        bind('ext_class', s)
                    else:
                        bind('ext_alias', s if key == 'alias' else 'widget.' + s)
            elif key in ('requires', 'uses', 'override', 'singleton'):
                continue
            elif key == 'listeners' and value is not None and value[0] == 'object':
                for inner in value[3]:   # `this` in a listener is the component
                    iv = inner[3][-1] if inner[0] == 'pair' and inner[3] else None
                    if iv is not None and iv[0] in _JS_FUNCTION_VALUES:
                        self.walk(iv, fqn, fqn, None)
                    elif inner[0] == 'method_definition':
                        self.walk(inner, fqn, fqn, None)
                    else:
                        rest.append(inner)
            elif key in ('statics', 'inheritableStatics') and value is not None and \
                    value[0] == 'object':
                for inner in value[3]:
                    self._ext_member(fqn, inner, static=1) or rest.append(inner)
            elif not self._ext_member(fqn, m):
                rest.append(m)
        for m in rest:
            if m[0] not in ('{', '}', ',', 'comment'):
                self.walk(m, fqn, fqn, None)

    def _ext_member(self, cls: str, m: ASTNode, static: int = 0) -> bool:
        """A function member of an `Ext.define` config as `cls::name`; False if it is not one."""
        name = self._member_key(m)
        value = m[3][-1] if m[0] == 'pair' and m[3] else None
        if not name or not (m[0] == 'method_definition' or (
                value is not None and value[0] in _JS_FUNCTION_VALUES)):
            return False
        mfqn = f"{cls}::{name}"
        if mfqn in self.local_fqns:
            return False
        self.add_symbol(mfqn, 'method', m, parent=cls, static=static)
        self.walk(m if value is None else value, mfqn, cls, None)
        return True

    def _result_call(self, from_fqn: str, node: ASTNode, callee: str,
                     member: Optional[str]) -> None:
        """A call of `member` on what `callee()` returns (of the result itself when None):
        the callee's own edge, with `('js_ret', member)` as its receiver for pass 2."""
        mark = len(self.edges)
        self._ref(from_fqn, node, callee, None)
        for e in self.edges[mark:]:
            e.method_name = member
            if e.edge_type != 'DYNAMIC_UNRESOLVED':
                e.receiver = ('js_ret', member)

    def _ref(self, from_fqn: str, node: ASTNode, name: str, prop: Optional[str]) -> None:
        """A call of `name(...)` or `name.prop(...)`; prop '#new' for `new name(...)`."""
        entry = self.scope.get(name)
        if name in self.results and prop != '#new' and (
                entry is None or (entry[0] == 'local' and entry[2] == 'value')):
            # `const toast = useToast(); toast.add()`, `const { t } = useI18n(); t()`.
            callee, member = self.results[name]
            if member is None or prop is None:   # `const lp = useLocalePath(); lp('/')`
                self._result_call(from_fqn, node, callee, member or prop)
            else:
                self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED', method_name=prop)
            return
        if entry is None and prop is None and name in self.vue_members and \
                self.in_template(node[1]):
            # Options API: a template name is the component's method.
            self.edge(from_fqn, node, 'js_direct', to_fqn=self.vue_members[name])
            return
        if entry is None and self.vue is not None and name in VUE_MACROS:
            self.edge(from_fqn, node, 'js_direct', to_fqn=f"npm:vue:{name}")
            return
        if entry is None and name in self.nested_names and prop in (None, '#new'):
            # A function nested in another (an IIFE's), bound once in the file.
            self.edge(from_fqn, node, 'js_direct', to_fqn=self.nested_names[name])
            return
        if entry is None:
            if name in JS_GLOBALS:
                target = f"js:{name}" + (f"::{prop}" if prop and prop != '#new' else '')
                self.edge(from_fqn, node, 'js_direct', to_fqn=target)
            elif self.nuxt is None and self._undeclared(name):
                # Another script's top-level name (`doAjax()`), or ExtJS (`Ext.getCmp()`).
                self.edge(from_fqn, node, 'js_global', via_method=name, prop_name=prop,
                          method_name=prop if prop and prop != '#new' else None)
            elif self.nuxt is not None and prop != '#new' and name not in self.declared:
                ctxs = {'app': 'app,shared', 'server': 'server,shared'}.get(self.nuxt_ctx, 'shared')
                self.edge(from_fqn, node, 'js_auto', to_fqn=self.nuxt.external(name, self.nuxt_ctx),
                          scope_class=f"nuxt:{self.nuxt.root}|{ctxs}", via_method=name,
                          prop_name=prop, method_name=prop)
            else:
                # A parameter, a local variable, or an undeclared global: unknown.
                self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED',
                          method_name=prop if prop and prop != '#new' else None)
            return
        if entry[0] == 'import':
            self.edge(from_fqn, node, 'js_import', scope_class=entry[1], via_method=entry[2],
                      prop_name=prop, method_name=prop if prop and prop != '#new' else None)
            return
        fqn, kind = entry[1], entry[2]
        if prop is None or prop == '#new':
            if kind in ('function', 'class') or prop == '#new':
                self.edge(from_fqn, node, 'js_this' if prop == '#new' else 'js_direct',
                          to_fqn=None if prop == '#new' else fqn,
                          current_class=fqn, method_name='constructor' if prop else None)
            else:
                self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED')
        elif kind in ('class', 'object'):
            self.edge(from_fqn, node, 'js_this', current_class=fqn, method_name=prop)
        else:
            self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED', method_name=prop)

    def new(self, node: ASTNode, from_fqn: str) -> None:
        ctor = next((c for c in node[3] if c[0] not in ('new', 'arguments', 'type_arguments')),
                    None)
        if ctor is None:
            return
        if ctor[0] == 'identifier':
            self._ref(from_fqn, node, get_text(ctor, self.code), '#new')
        elif ctor[0] == 'member_expression' and ctor[3] and ctor[3][0][0] == 'identifier':
            entry = self.scope.get(get_text(ctor[3][0], self.code))
            prop = get_text(ctor[3][-1], self.code)
            path = self._dotted(ctor)
            if entry and entry[0] == 'import' and entry[2] == '*':
                self.edge(from_fqn, node, 'js_import', scope_class=entry[1], via_method=prop,
                          prop_name='#new', method_name=prop)
            elif path is not None and self.nuxt is None and self._undeclared(path.split('.')[0]):
                self.edge(from_fqn, node, 'js_ext_new', via_method=path)   # new Ext.data.Store()
            else:
                self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED')
        elif self._dotted(ctor) is not None and self.nuxt is None and \
                self._undeclared(self._dotted(ctor).split('.')[0]):
            self.edge(from_fqn, node, 'js_ext_new', via_method=self._dotted(ctor))
        else:
            self.edge(from_fqn, node, 'dynamic', 'DYNAMIC_UNRESOLVED')

    def run(self, root: ASTNode) -> Tuple[List[Symbol], List[RawEdge]]:
        last = max(1, self.line(max(0, len(self.code) - 1)))
        self.symbols.append(Symbol(None, self.module, 'file', self.rel, 1, last, None, None,
                                   None, 0, 0, None, self.fhash, self.indexed_at))
        self.collect_scope(root)
        counts, self.results = _js_declared_names(root, self.code)
        self.counts = counts
        if self.nuxt is not None:
            self.declared = set(counts)
        self._collect_nested(root)
        # Object-literal methods are known before any body is walked (`this.m()` there).
        self.declarations(root)
        self.template_refs()
        if self.nuxt is not None:
            self.nuxt_exports()
        self._fix_nested()
        self._script_globals(root)
        if self.form_template is not None:
            self._template_includes()
        return self.symbols, self.edges

    def _template_includes(self) -> None:
        """`//T:{key:Name}` pastes template Name into this one when it is rendered, so
        Name's form events go to this template's forms: 'tpl_include' bindings."""
        for m in TEMPLATE_INCLUDE_RE.finditer(self.code):
            name = m.group(1).decode('utf-8', errors='replace').strip()
            if name and name != self.form_template:
                self.edges.append(RawEdge(
                    self.module, self.form_template, 'EXTENDS', None, self.rel,
                    self.line(m.start()), 'binding', method_name='tpl_include',
                    scope_class=name))

    def _collect_nested(self, root: ASTNode) -> None:
        """Functions declared inside another scope whose name the file binds only there:
        `function f() {}` and `var f = function () {}` in an IIFE or a function body."""
        stack = list(root[3])
        while stack:
            n = stack.pop()
            stack.extend(n[3])
            name: Optional[str] = None
            fn: Optional[ASTNode] = None
            if n[0] in _JS_FUNCTION_NODES:
                name, fn = _js_name(n, self.code), n
            elif n[0] == 'variable_declarator':
                name_node, value = self._declarator_parts(n)
                if name_node is not None and name_node[0] == 'identifier' and \
                        value is not None and value[0] in _JS_FUNCTION_VALUES:
                    name, fn = get_text(name_node, self.code), value
            if name and fn is not None and name not in self.scope and \
                    self.counts.get(name) == 1:
                self.nested[id(n)] = (name, fn)
                self.nested_names[name] = self.fqn(name)

    def _fix_nested(self) -> None:
        """Calls of a nested function: to the factory member it became, and unresolved
        when it got no symbol (its fqn was taken)."""
        targets = set(self.nested_names.values())
        for e in self.edges:
            if e.kind != 'js_direct' or e.to_fqn not in targets:
                continue
            if e.to_fqn in self.nested_moved:
                e.to_fqn = self.nested_moved[e.to_fqn]
            elif e.to_fqn not in self.local_fqns:
                e.kind, e.edge_type, e.to_fqn = 'dynamic', 'DYNAMIC_UNRESOLVED', None

    def _script_globals(self, root: ASTNode) -> None:
        """A classic script (no import/export, not a SFC) shares its top-level functions,
        classes and objects with every other script on the page: `js_global` bindings."""
        if self.vue is not None or any(
                s[0] in ('import_statement', 'export_statement') for s in root[3]):
            return
        for name, (where, fqn, kind) in sorted(self.scope.items()):
            if where == 'local' and kind in ('function', 'class', 'object') and \
                    fqn in self.local_fqns:
                self.edges.append(RawEdge(self.module, fqn, 'EXTENDS', None, self.rel, 1,
                                          'binding', method_name='js_global', scope_class=name))

    def nuxt_exports(self) -> None:
        """`nuxt_import` bindings for what an auto-import dir's file exports, or the
        component a components/ file registers."""
        nuxt = self.nuxt
        root = f"nuxt:{nuxt.root}"
        rows: List[Tuple[str, str, int]] = []
        ctx = nuxt.import_context(self.rel)
        if ctx is not None:
            # unimport names a default export after the file: camelCased when it has -_.
            stem = posixpath.basename(self.rel).rsplit('.', 1)[0]
            if stem == 'index':
                stem = posixpath.basename(posixpath.dirname(self.rel))
            default_as = stem
            if re.search(r'[-_.]', stem):
                default_as = ''.join(p[:1].upper() + p[1:] for p in _split_by_case(stem))
                default_as = default_as[:1].lower() + default_as[1:]
            for name, offset in self.exported:
                as_name = default_as if name == 'default' else name
                rows.append((f"{root}|{ctx}|{as_name}", f"{self.rel}|{name}", offset))
        component = nuxt.component_name(self.rel)
        if component is not None:
            rows.append((f"{root}|component|{component}", f"{self.rel}|default", 0))
        for abstract, concrete, offset in rows:
            self.edges.append(RawEdge(self.module, concrete, 'EXTENDS', None, self.rel,
                                      self.line(offset), 'binding', method_name='nuxt_import',
                                      scope_class=abstract))


def _js_edge_spec(e: RawEdge) -> List[Any]:
    """What pass 2 needs to resolve `e`, as JSON for a `bindings` row."""
    return [e.kind, e.to_fqn, e.scope_class, e.via_method, e.prop_name, e.current_class,
            e.method_name, e.receiver]


def _js_spec_edge(spec: List[Any], file: str) -> RawEdge:
    kind, to_fqn, scope_class, via_method, prop_name, current_class, method_name, receiver = spec
    return RawEdge('', to_fqn, 'CALLS', None, file, 0, kind, scope_class=scope_class,
                   via_method=via_method, prop_name=prop_name, current_class=current_class,
                   method_name=method_name, receiver=tuple(receiver) if receiver else None)


_JS_PATTERN_NODES = ('identifier', 'shorthand_property_identifier_pattern', 'object_pattern',
                     'array_pattern', 'rest_pattern', 'assignment_pattern',
                     'object_assignment_pattern', 'pair_pattern', 'required_parameter',
                     'optional_parameter')


def _js_declared_names(root: ASTNode, code: bytes
                       ) -> Tuple[Dict[str, int], Dict[str, Tuple[str, Optional[str]]]]:
    """
    (how many times the file binds each name in any scope -- variables, functions, classes,
    parameters, catch variables -- and the names bound from a call: `x = f()` -> (f, None),
    `{ a, b: c } = await f()` -> a: (f, 'a'), c: (f, 'b')). Flow-insensitive: a local `t`
    hides an auto-imported `t` file-wide.
    """
    names: Dict[str, int] = {}
    results: Dict[str, Tuple[str, Optional[str]]] = {}

    def add(name: str) -> None:
        names[name] = names.get(name, 0) + 1

    def pattern(n: ASTNode) -> None:
        t = n[0]
        if t in ('identifier', 'shorthand_property_identifier_pattern'):
            add(get_text(n, code))
        elif t in ('assignment_pattern', 'object_assignment_pattern'):
            if n[3]:
                pattern(n[3][0])
        elif t == 'pair_pattern':
            if n[3]:
                pattern(n[3][-1])
        elif t in _JS_PATTERN_NODES:
            for c in n[3]:
                if c[0] == '=':
                    break
                if c[0] in _JS_PATTERN_NODES:
                    pattern(c)

    def call_result(d: ASTNode) -> None:
        name_node, value = _JSExtractor._declarator_parts(d)
        if value is not None and value[0] == 'await_expression' and value[3]:
            value = value[3][-1]
        if value is None or value[0] != 'call_expression' or not value[3] or \
                value[3][0][0] != 'identifier' or value[3][-1][0] != 'arguments':
            return
        callee = get_text(value[3][0], code)
        if callee == 'require':
            return
        if name_node[0] == 'identifier':
            results[get_text(name_node, code)] = (callee, None)
        elif name_node[0] == 'object_pattern':
            for p in name_node[3]:
                if p[0] == 'shorthand_property_identifier_pattern':
                    n = get_text(p, code)
                    results[n] = (callee, n)
                elif p[0] == 'pair_pattern' and len(p[3]) >= 3 and \
                        p[3][0][0] == 'property_identifier' and p[3][-1][0] == 'identifier':
                    results[get_text(p[3][-1], code)] = (callee, get_text(p[3][0], code))

    stack = [root]
    while stack:
        n = stack.pop()
        t = n[0]
        if t == 'variable_declarator' and n[3]:
            pattern(n[3][0])
            call_result(n)
        elif t in ('formal_parameters', 'catch_clause'):
            for c in n[3]:
                if c[0] in _JS_PATTERN_NODES:
                    pattern(c)
        elif t == 'arrow_function' and n[3] and n[3][0][0] == 'identifier':
            add(get_text(n[3][0], code))
        elif t in _JS_FUNCTION_NODES + _JS_CLASS_NODES + ('function_expression', 'class'):
            name = _js_name(n, code)
            if name:
                add(name)
        stack.extend(n[3])
    # Only a name bound once in the whole file is known to hold that result everywhere.
    return names, {k: v for k, v in results.items() if names.get(k) == 1}


def parse_js_pass1(rel_path: str, code: bytes, fhash: str, root: ASTNode, indexed_at: str,
                   target_path: str, vue: Optional[VueTemplate] = None
                   ) -> Tuple[List[Symbol], List[RawEdge]]:
    return _JSExtractor(rel_path, code, fhash, indexed_at, target_path, vue).run(root)


class JSResolver:
    """Pass 2 for kind js_* raw edges: module files, exports, class hierarchy."""

    def __init__(self, hierarchy: 'HierarchyResolver', symbols: Iterable[Symbol],
                 bindings: Iterable[Tuple[str, str, str, str]]):
        self.h = hierarchy
        self.fqns = hierarchy.symbol_fqns
        self.modules: Set[str] = {
            s.fqn[5:] for s in symbols
            if s.type == 'file' and js_dialect(s.fqn[5:]) is not None}
        # `<module>:<exported>` -> local fqn, or `<base>|<imported>` re-exports.
        self.exports: Dict[str, str] = {}
        self.reexports: Dict[str, List[str]] = {}
        # Nuxt auto-imports: `nuxt:<root>|<context>|<name>` -> `<module>|<export>`s.
        self.nuxt: Dict[str, Set[str]] = {}
        # Vue listeners: rows until the first emit, then (component, event) -> handler edges.
        self._listener_rows: List[Tuple[str, str, str]] = []
        self._listeners: Optional[Dict[Tuple[str, str], List[RawEdge]]] = None
        # classic scripts' top-level names, ExtJS class names and aliases -> fqns.
        self.js_global: Dict[str, Set[str]] = {}
        self.ext_class: Dict[str, Set[str]] = {}
        self.ext_alias: Dict[str, Set[str]] = {}
        for abstract, concrete, kind, _file in bindings:
            if kind == 'js_export':
                self.exports.setdefault(abstract, concrete)
            elif kind == 'js_reexport':
                self.reexports.setdefault(abstract, []).append(concrete)
            elif kind == 'nuxt_import':
                self.nuxt.setdefault(abstract, set()).add(concrete)
            elif kind == 'vue_listener':
                self._listener_rows.append((abstract, concrete, _file))
            elif kind in ('js_global', 'ext_class', 'ext_alias'):
                getattr(self, kind).setdefault(abstract, set()).add(concrete)
        self._module_cache: Dict[str, Optional[str]] = {}

    def module(self, base: Optional[str]) -> Optional[str]:
        """The indexed module a 'path:<base>' names: as written, + extension, /index."""
        if base is None or not base.startswith('path:'):
            return None
        if base in self._module_cache:
            return self._module_cache[base]
        b = base[5:]
        found = b if b in self.modules else None
        if found is None:
            for cand in [b + e for e in JS_RESOLVE_EXTENSIONS] + \
                    [posixpath.join(b, 'index' + e) for e in JS_RESOLVE_EXTENSIONS]:
                if cand in self.modules:
                    found = cand
                    break
        self._module_cache[base] = found
        return found

    def export(self, module: str, name: str, depth: int = 0) -> Optional[str]:
        """The symbol `name` exported by `module` is, following re-exports; None if none."""
        key = f"{module}:{name}"
        if key in self.exports:
            return self.exports[key]
        if key in self.fqns:
            return key
        if depth >= MAX_REEXPORT_DEPTH:
            return None
        for concrete in self.reexports.get(key, ()):   # export { x } / * as x from '...'
            base, _, imported = concrete.rpartition('|')
            if base.startswith('npm:'):
                return base if imported == '*' else f"{base}:{imported}"
            target = self.module(base)
            if target is None:
                continue
            if imported == '*':
                return 'file:' + target
            hit = self.export(target, imported, depth + 1)
            if hit is not None:
                return hit
        if name != 'default':
            for concrete in self.reexports.get(f"{module}:*", ()):   # export * from '...'
                target = self.module(concrete.rpartition('|')[0])
                hit = self.export(target, name, depth + 1) if target else None
                if hit is not None:
                    return hit
        elif module.endswith('.vue'):
            return 'file:' + module   # a <script setup> component is its file
        return None

    def method(self, cls: str, name: str) -> Optional[str]:
        """`cls::name` or the nearest ancestor's; None when nothing declares it."""
        seen: Set[str] = set()
        todo = [cls]
        while todo:
            c = todo.pop(0)
            if c in seen:
                continue
            seen.add(c)
            fqn = f"{c}::{name}"
            if fqn in self.fqns:
                return fqn
            todo.extend(self.h.parents.get(c, ()))
        return None

    def _external_parent(self, cls: str) -> Optional[str]:
        """The first ancestor outside the index (`extends Vue`, a package class)."""
        seen: Set[str] = set()
        todo = [cls]
        while todo:
            c = todo.pop(0)
            if c in seen:
                continue
            seen.add(c)
            for p in self.h.parents.get(c, ()):
                if p not in self.fqns:
                    return p
                todo.append(p)
        return None

    def imported(self, base: Optional[str], name: str) -> Optional[str]:
        """What an imported binding is: a symbol, a module, or a named package export."""
        if base is None:
            return None
        if base.startswith('npm:'):
            return base if name == '*' else f"{base}:{name}"
        mod = self.module(base)
        if mod is None:   # not indexed: excluded, an asset, outside the tree
            return f"file:{base[5:]}" + ('' if name == '*' else f":{name}")
        if name == '*':
            return 'file:' + mod
        # A name the module does not export (yet) stays `<module>:<name>`, external:
        # when it appears, --incremental flips the edge like any other appeared symbol.
        return self.export(mod, name) or f"{mod}:{name}"

    def member(self, target: str, prop: str) -> Optional[str]:
        """
        `target.prop`: a namespace's export or a class's (inherited) method. None when
        an indexed class or object has no such member (a property holding a function,
        a mixin -- not knowable here).
        """
        if target.startswith('file:') and target[5:] in self.modules:
            return self.export(target[5:], prop) or f"{target[5:]}:{prop}"
        found = self.method(target, prop)
        if found is not None:
            return found
        if target in self.fqns:
            ext = self._external_parent(target)
            return f"{ext}::{prop}" if ext else None
        return f"{target}::{prop}"

    def auto_import(self, scope: str, name: str) -> Tuple[bool, Optional[str]]:
        """
        (found, target) for a Nuxt auto-imported `name`: the first context (`app`, then
        `shared`) whose dirs export it. Two files exporting it leave it unresolved --
        Nuxt keeps one by scan order, which is not knowable here.
        """
        root, _, ctxs = scope.rpartition('|')
        for ctx in ctxs.split(','):
            hits = self.nuxt.get(f"{root}|{ctx}|{name}")
            if not hits:
                continue
            if len(hits) > 1:
                return True, None
            module, _, exported = next(iter(hits)).rpartition('|')
            if exported == 'default' and module.endswith('.vue'):
                return True, 'file:' + module
            return True, self.export(module, exported) or f"{module}:{exported}"
        return False, None

    def result_member(self, raw: RawEdge) -> Edge:
        """
        `member` of what the callee returns: an indexed factory's returned member
        (`useFormat::formatCurrency`, a store's action), or `<external>()::member` for a
        package's or the framework's (`npm:primevue:useToast()::add`). An indexed callee
        that returns no such member leaves the call unresolved.
        """
        member = raw.receiver[1]
        callee = self.resolve(replace(raw, receiver=None))
        to_fqn = None
        target = callee.to_fqn
        if target is None or target.rpartition(':')[2] in JS_REACTIVE_CALLS:
            pass   # `ref('').trim()` in a template calls the unwrapped value: unknown
        elif target in self.fqns:
            to_fqn = f"{target}::{member}" if member else None
            if to_fqn not in self.fqns:
                to_fqn = None
        else:
            to_fqn = f"{target}()" + (f"::{member}" if member else '')
        if to_fqn is None:
            return Edge(None, raw.from_fqn, None, 'DYNAMIC_UNRESOLVED', raw.raw_expression,
                        raw.file, raw.line, callee_name=(member or '').lower() or None)
        return Edge(None, raw.from_fqn, to_fqn, raw.edge_type, raw.raw_expression,
                    raw.file, raw.line)

    @staticmethod
    def _event_key(event: str) -> str:
        """`update-item` and `updateItem` are one event to Vue."""
        return event.replace('-', '').lower()

    def listeners(self) -> Dict[Tuple[str, str], List[RawEdge]]:
        if self._listeners is None:
            self._listeners = {}
            for tag, handler, file in self._listener_rows:
                component = self.resolve(_js_spec_edge(json.loads(tag), file)).to_fqn
                if component is None or not component.startswith('file:'):
                    continue
                event, *spec = json.loads(handler)
                self._listeners.setdefault((component[5:], self._event_key(event)), []).append(
                    _js_spec_edge(spec, file))
        return self._listeners

    def emit_edges(self, raw: RawEdge) -> List[Edge]:
        """
        `emit('x')` in a component: CALLS edges to what its parents run on `@x`, through
        parents that re-emit it (`@x="v => emit('x', v)"`). Only handlers in the index:
        the emit's own edge into Vue stays, and an inline `@x="n++"` has no target.
        """
        targets: List[str] = []
        seen: Set[Tuple[str, str]] = set()
        todo = [(raw.scope_class or '', self._event_key(raw.via_method or ''))]
        while todo:
            key = todo.pop(0)
            if key in seen:
                continue
            seen.add(key)
            for handler in self.listeners().get(key, ()):
                if handler.kind == 'js_emit':
                    todo.append((handler.scope_class or '',
                                 self._event_key(handler.via_method or '')))
                    continue
                target = self.resolve(handler).to_fqn
                if target in self.fqns and target not in targets:
                    targets.append(target)
        return [Edge(None, raw.from_fqn, t, 'CALLS', raw.raw_expression, raw.file, raw.line)
                for t in targets]

    def ext_target(self, name: str) -> Optional[str]:
        """The class `Ext.define`d as `name`; ExtJS's own `Ext.*` external when none is;
        None for two definitions or an unknown name."""
        hits = self.ext_class.get(name)
        if hits:
            return next(iter(hits)) if len(hits) == 1 else None
        return f"js:{name}" if name == 'Ext' or name.startswith('Ext.') else None

    def global_target(self, name: str) -> Optional[str]:
        """A global name: one script's top-level function/class/object, else an ExtJS
        class. Two scripts declaring it leave it unknown (load order decides)."""
        hits = self.js_global.get(name)
        if hits:
            return next(iter(hits)) if len(hits) == 1 else None
        return self.ext_target(name)

    def xtype_edge(self, raw: RawEdge) -> Optional[Edge]:
        """`xtype: 'x'` -> the one class aliased `widget.x`; no edge for ExtJS's own."""
        hits = self.ext_alias.get(raw.via_method or '')
        if not hits or len(hits) > 1:
            return None
        return Edge(None, raw.from_fqn, next(iter(hits)), raw.edge_type, raw.raw_expression,
                    raw.file, raw.line)

    def class_target(self, raw: RawEdge) -> Optional[str]:
        if raw.to_fqn is not None or raw.scope_class is None:
            return raw.to_fqn
        if raw.scope_class == EXT_CLASS_SCOPE:
            return self.ext_target(raw.via_method or '')
        target = self.imported(raw.scope_class, raw.via_method or '*')
        if target is not None and raw.prop_name:
            return self.member(target, raw.prop_name)
        return target

    def resolve(self, raw: RawEdge) -> Edge:
        if raw.receiver is not None and raw.receiver[0] == 'js_ret':
            return self.result_member(raw)
        to_fqn: Optional[str] = None
        kind = raw.kind

        def unresolved() -> Edge:
            return Edge(None, raw.from_fqn, None, 'DYNAMIC_UNRESOLVED', raw.raw_expression,
                        raw.file, raw.line,
                        callee_name=(raw.method_name or '').lower() or None)

        if kind == 'js_direct':
            to_fqn = raw.to_fqn
        elif kind == 'js_module':
            base = raw.scope_class
            if base is not None and base.startswith('npm:'):
                spec = base[4:]
                parts = spec.split('/')
                to_fqn = 'npm:' + '/'.join(parts[:2] if spec.startswith('@') else parts[:1])
            elif base is not None:
                mod = self.module(base)
                to_fqn = 'file:' + (mod or base[5:])
        elif kind == 'js_component':
            to_fqn = self.imported(raw.scope_class, raw.via_method or 'default')
            if to_fqn is None:
                return unresolved()
            if to_fqn.endswith('.vue:default'):
                to_fqn = 'file:' + to_fqn[:-len(':default')]
        elif kind == 'js_auto':
            found, to_fqn = self.auto_import(raw.scope_class or '', raw.via_method or '')
            if not found:   # not the project's: Vue's, Nuxt's or a module's, if any
                to_fqn = raw.to_fqn and raw.to_fqn + (f"::{raw.prop_name}" if raw.prop_name else '')
            elif to_fqn is not None and raw.prop_name:
                to_fqn = self.member(to_fqn, raw.prop_name)
            if to_fqn is None:
                return unresolved()
        elif kind == 'js_auto_component':
            found, to_fqn = self.auto_import(raw.scope_class or '', raw.via_method or '')
            if not found and raw.prop_name:   # <LazyNewsCard>
                found, to_fqn = self.auto_import(raw.scope_class or '', raw.prop_name)
            if not found:
                to_fqn = raw.to_fqn
            if to_fqn is None:
                return unresolved()
        elif kind == 'js_extends':
            to_fqn = self.class_target(raw)
            if to_fqn is None:
                return unresolved()
        elif kind in ('js_this', 'js_super'):
            cls = raw.current_class or ''
            name = raw.method_name or ''
            if kind == 'js_super':
                parents = self.h.parents.get(cls, ())
                if not parents:
                    return unresolved()
                cls = parents[0]
            to_fqn = self.method(cls, name)
            if to_fqn is None:
                if name == 'constructor':
                    to_fqn = cls if cls in self.fqns else None
                else:
                    ext = cls if cls not in self.fqns else self._external_parent(cls)
                    to_fqn = f"{ext}::{name}" if ext else None
            if to_fqn is None:
                return unresolved()
        elif kind in ('js_global', 'js_ext_new'):
            name = raw.via_method or ''
            target = self.global_target(name) if kind == 'js_global' else self.ext_target(name)
            prop = '#new' if kind == 'js_ext_new' else raw.prop_name
            if target is None:
                return unresolved()
            if prop == '#new':
                to_fqn = self.method(target, 'constructor') or target
            elif prop:
                to_fqn = self.member(target, prop)
            else:
                to_fqn = target
            if to_fqn is None:
                return unresolved()
        elif kind == 'js_import':
            target = self.imported(raw.scope_class, raw.via_method or '*')
            if target is None:
                return unresolved()
            prop = raw.prop_name
            if prop == '#new':
                to_fqn = self.method(target, 'constructor') or target
            elif prop:
                to_fqn = self.member(target, prop)
                if to_fqn is None:
                    return unresolved()
            else:
                to_fqn = target
        return Edge(None, raw.from_fqn, to_fqn, raw.edge_type, raw.raw_expression,
                    raw.file, raw.line)


# ---- Blade views ---------------------------------------------------------
# A `*.blade.php` file is HTML to Tree-sitter: its `{{ }}` echoes and directives are
# text, so a view contributed no edges at all. blade_to_php() rewrites the Blade parts
# into PHP before parsing -- an echo into `echo X;`, `@foreach (X)` into `foreach (X) {}`
# (so loop variables are typed), a directive's arguments into an array statement --
# keeping every byte that is PHP where it was on its line, so line numbers stay exact.
# A view reference (`@include`, `@extends`, `<x-alert>`) becomes a marker call
# `__cgm_view_<directive>(...)` that extract_calls_from_body turns into a kind 'view'
# edge; pass 2 resolves it to a view file or a component class.
BLADE_SUFFIX = '.blade.php'
BLADE_MARKER = '__cgm_view_'
# Directives whose view-name argument(s) make a view edge, by argument index.
BLADE_VIEW_DIRECTIVES = {
    'include': (0,), 'includeif': (0,), 'includewhen': (1,), 'includeunless': (1,),
    'includefirst': (0,), 'extends': (0,), 'extendsfirst': (0,), 'component': (0,),
    'componentfirst': (0,), 'each': (0, 3), 'livewire': (0,),
}
# Directives whose arguments are plain PHP expressions: `@if($a)` -> `[$a];`.
# Anything else spelled `@word(...)` is left as text, as Blade itself does with a
# name it has no compiler for (`@media (...)` in CSS, Alpine's `@click`).
BLADE_EXPR_DIRECTIVES = frozenset((
    'if', 'elseif', 'unless', 'isset', 'empty', 'switch', 'case', 'while', 'error', 'auth', 'elseauth', 'guest',
    'elseguest', 'env', 'production', 'hassection', 'sectionmissing', 'session', 'context',
    'checked', 'selected', 'disabled', 'readonly', 'required', 'class', 'style', 'json', 'js',
    'dd', 'dump', 'lang', 'choice', 'method', 'section', 'yield', 'push', 'prepend', 'pushif',
    'pushonce', 'prependonce', 'stack', 'hasstack', 'props', 'aware', 'once', 'break',
    'continue', 'unset', 'slot', 'vite', 'entangle', 'this', 'persist', 'teleport',
    'fragment', 'includeisolated', 'bool',
))
BLADE_LOOP_DIRECTIVES = {'foreach': 'foreach', 'forelse': 'foreach', 'for': 'for'}
# `@can('update', $post)` -> a marker call read as `Gate::check(...)`.
BLADE_ABILITY_DIRECTIVES = frozenset((
    'can', 'cannot', 'canany', 'elsecan', 'elsecannot', 'elsecanany',
))
# Variables every view (or component view) has without being passed them.
BLADE_VIEW_VARS = {
    '$errors': '\\Illuminate\\Support\\ViewErrorBag',
    '$__env': '\\Illuminate\\View\\Factory',
    '$attributes': '\\Illuminate\\View\\ComponentAttributeBag',
    '$slot': '\\Illuminate\\View\\ComponentSlot',
}
# Livewire: the base class of components, and the namespaces whose classes
# render `livewire.<kebab-path>` by default and answer `<livewire:a.b-c>` (2.x, 3.x).
LIVEWIRE_COMPONENT = 'Livewire\\Component'
LIVEWIRE_NAMESPACES = ('App\\Http\\Livewire\\', 'App\\Livewire\\')


def _kebab(word: str) -> str:
    """Laravel's `Str::kebab`: `OrderListPage` -> `order-list-page`."""
    return re.sub(r'(.)(?=[A-Z])', r'\1-', word).lower()


def livewire_default_view(cls: str) -> Optional[str]:
    """`App\\Http\\Livewire\\Cart\\CartPanel` -> `livewire.cart.cart-panel`; None outside the namespaces."""
    for ns in LIVEWIRE_NAMESPACES:
        if cls.startswith(ns):
            return 'livewire.' + '.'.join(_kebab(seg) for seg in cls[len(ns):].split('\\'))
    return None


# view_var_type() answers besides a type.
VIEW_VAR_ABSENT = 'absent'
VIEW_VAR_UNKNOWN = 'unknown'


def _as_tuple(value: Any) -> Any:
    """A receiver descriptor back from JSON: lists become tuples again."""
    return tuple(_as_tuple(v) for v in value) if isinstance(value, list) else value


# A param_types key (never a variable name) marking a Blade view's top-level scope.
VIEW_SCOPE = '#view'
# `<x-slot>` and `<x-dynamic-component>` are not components to resolve.
BLADE_NON_COMPONENTS = ('slot', 'dynamic-component')
# `<livewire:styles/>` and friends are assets or a dynamic name, not a component.
LIVEWIRE_NON_COMPONENTS = ('styles', 'scripts', 'is', 'dynamic-component')
# `wire:<event>="method(...)"` calls a method of the component that renders the
# view; these `wire:` attributes take something else (a property, a key).
WIRE_NON_ACTIONS = frozenset((
    'model', 'loading', 'target', 'key', 'ignore', 'dirty', 'offline', 'id', 'navigate',
    'transition', 'stream', 'replace', 'show', 'text', 'cloak', 'current', 'ref', 'confirm'))
# `wire:sortable.item="{{ $id }}"`: the livewire-sortable plugin's non-action parts.
WIRE_SORTABLE_PARTS = frozenset(('item', 'handle', 'options', 'item-group'))
VIEW_NAME_RE = re.compile(r'^[\w\-]+(?:::[\w\-]+)?(?:[./][\w\-]+)*$')
VIEW_EXTENSIONS = ('.blade.php', '.php')
APP_COMPONENT_NS = 'App\\View\\Components\\'
# `<x-mail::button>` renders the view `mail::button`, whose namespace the mail
# markdown renderer points at the HTML component directories (published copy first).
MAIL_COMPONENT_DIRS = ('resources/views/vendor/mail/html',
                       'vendor/laravel/framework/src/Illuminate/Mail/resources/views/html')
# `Blade::...` / `View::...` registrations read in pass 1 (binding kinds).
BLADE_FACADES = frozenset(('blade', 'illuminate\\support\\facades\\blade'))
VIEW_FACADES = frozenset(('view', 'illuminate\\support\\facades\\view'))
VIEW_REGISTRATION_METHODS = frozenset((
    'loadviewsfrom', 'addnamespace', 'anonymouscomponentpath', 'anonymouscomponentnamespace',
    'componentnamespace', 'component'))
PATH_HELPERS = {'resource_path': 'resources', 'base_path': '', 'app_path': 'app',
                'database_path': 'database', 'public_path': 'public',
                'storage_path': 'storage', 'config_path': 'config'}
MAX_BLADE_SCAN = 20000

_BLADE_TOKEN = re.compile(
    r'\{\{--|\{\{|\{!!|@|<\?php|<\?=|<x[-:]|<livewire:|(?<=\s)wire:[\w.\-]+\s*=\s*["\']')
_BLADE_DIRECTIVE = re.compile(r'@(\w+)([ \t]*)')
_X_TAG_NAME = re.compile(r'<(x[-:]|livewire:)([\w\-:.]*)')
_WIRE_ATTR = re.compile(r'wire:([\w.\-]+)\s*=\s*(["\'])')
_WIRE_CALL = re.compile(r'\s*([A-Za-z_]\w*)\s*(?:\(.*\))?\s*;?\s*$', re.S)
_X_ATTR_NAME = re.compile(r'[\w\-:.@%#]+')
_ASCII_WORD = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_')
_BLADE_INJECT = re.compile(r'''\s*(['"])(\w+)\1\s*,\s*(.*?)\s*$''', re.S)
_BLADE_QUOTED_CLASS = re.compile(r'''^(['"])\\?([A-Za-z_][\w\\]*)\1$''')
_BLADE_USE = re.compile(r'''\s*(['"])\\?([A-Za-z_][\w\\]*)\1\s*(?:,\s*(['"])(\w+)\3\s*)?$''')


def is_blade(rel_path: str) -> bool:
    return rel_path.endswith(BLADE_SUFFIX)


def _paren_end(s: str, i: int) -> int:
    """Index just past the `)` matching the `(` at s[i], skipping quoted strings; -1 if none."""
    depth = 0
    quote = None
    stop = min(len(s), i + MAX_BLADE_SCAN)
    while i < stop:
        ch = s[i]
        if quote:
            if ch == '\\':
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in '\'"':
            quote = ch
        elif ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def blade_to_php(code: bytes) -> bytes:
    """
    Blade source -> PHP source with the same newlines. Only Blade syntax is rewritten;
    HTML and `<?php ?>` blocks are copied as they are. Each rewritten span keeps its
    PHP slices (echo contents, directive arguments, bound attributes) verbatim and
    puts back the newlines of whatever it dropped, so a call inside `{{ }}` has the
    line it has in the file. Decoded as Latin-1 so offsets stay byte offsets.
    """
    s = code.decode('latin-1')
    n = len(s)
    out: List[str] = []
    last = 0

    def emit(start: int, end: int, parts: List[Any]) -> None:
        # parts: literal strings (no newlines) and (a, b) slices of s, in order.
        nonlocal last
        out.append(s[last:start])
        pos = start
        for part in parts:
            if isinstance(part, str):
                out.append(part)
            else:
                a, b = part
                out.append('\n' * s.count('\n', pos, a))
                out.append(s[a:b])
                pos = b
        out.append('\n' * s.count('\n', pos, end))
        last = end

    i = 0
    while i < n:
        m = _BLADE_TOKEN.search(s, i)
        if m is None:
            break
        p = m.start()
        tok = m.group(0)
        if tok == '{{--':
            end = s.find('--}}', p + 4)
            if end < 0:
                break
            emit(p, end + 4, [])
            i = end + 4
        elif tok in ('{{', '{!!'):
            closer = '}}' if tok == '{{' else '!!}'
            end = s.find(closer, p + len(tok))
            if end < 0:
                break
            emit(p, end + len(closer), ['<?php echo ', (p + len(tok), end), '; ?>'])
            i = end + len(closer)
        elif tok in ('<?php', '<?='):
            end = s.find('?>', p)
            i = n if end < 0 else end + 2
        elif tok == '@':
            i = _blade_directive(s, p, emit)
        elif tok.startswith('wire:'):
            i = _blade_wire_attr(s, p, emit)
        else:
            i = _blade_component_tag(s, p, emit)
    out.append(s[last:])
    return ''.join(out).encode('latin-1')


def _blade_directive(s: str, p: int, emit) -> int:
    """Rewrites the directive at s[p] (`@`) if it is one; returns where to scan next."""
    n = len(s)
    if p > 0 and s[p - 1] in _ASCII_WORD:
        return p + 1  # `user@example.com`: Blade's `\B@`
    if s.startswith('@@', p):
        return p + 2  # `@@if` is an escaped, literal `@if`
    for opener, closer in (('@{{', '}}'), ('@{!!', '!!}')):
        if s.startswith(opener, p):
            end = s.find(closer, p)
            return n if end < 0 else end + len(closer)
    m = _BLADE_DIRECTIVE.match(s, p)
    if m is None:
        return p + 1
    name = m.group(1)
    low = name.lower()
    j = m.end()
    has_args = j < n and s[j] == '('
    if low == 'verbatim':
        end = s.lower().find('@endverbatim', j)
        return n if end < 0 else end + len('@endverbatim')
    if low == 'php' and not has_args:
        end = s.lower().find('@endphp', j)
        if end < 0:
            return j
        emit(p, end + len('@endphp'), ['<?php ', (j, end), ' ?>'])
        return end + len('@endphp')
    if not has_args or not (low == 'php' or low in BLADE_VIEW_DIRECTIVES
                            or low in BLADE_ABILITY_DIRECTIVES
                            or low in BLADE_EXPR_DIRECTIVES or low in BLADE_LOOP_DIRECTIVES
                            or low in ('inject', 'use')):
        return p + 1 + len(name)
    close = _paren_end(s, j)
    if close < 0:
        return j
    args = (j + 1, close - 1)
    if low == 'php':
        emit(p, close, ['<?php ', args, '; ?>'])
    elif low in BLADE_VIEW_DIRECTIVES or low in BLADE_ABILITY_DIRECTIVES:
        emit(p, close, [f'<?php {BLADE_MARKER}{name}(', args, '); ?>'])
    elif low in BLADE_LOOP_DIRECTIVES:
        emit(p, close, [f'<?php {BLADE_LOOP_DIRECTIVES[low]} (', args, ') {} ?>'])
    elif low == 'inject':
        im = _BLADE_INJECT.match(s, args[0], args[1])
        if im is None:
            emit(p, close, ['<?php [', args, ']; ?>'])
        else:
            # `@inject('metrics', 'App\Services\Metrics')` -> `$metrics = app(...)`, so
            # the container lookup types `$metrics` like any other.
            cm = _BLADE_QUOTED_CLASS.match(im.group(3))
            target: Any = f'\\{cm.group(2)}::class' if cm else (im.start(3), im.end(3))
            emit(p, close, [f'<?php ${im.group(2)} = app(', target, '); ?>'])
    elif low == 'use':
        um = _BLADE_USE.match(s, args[0], args[1])
        if um is None:
            return close
        alias = f' as {um.group(4)}' if um.group(4) else ''
        emit(p, close, [f'<?php use {um.group(2)}{alias}; ?>'])
    else:
        emit(p, close, ['<?php [', args, ']; ?>'])
    return close


def _wire_action(directive: str, value: str) -> Optional[str]:
    """The component method `wire:<directive>="value"` calls, or None (`wire:model`, `$set(...)`)."""
    parts = directive.split('.')
    if parts[0] in WIRE_NON_ACTIONS or (parts[0].startswith('sortable') and len(parts) > 1
                                        and parts[1] in WIRE_SORTABLE_PARTS):
        return None
    m = _WIRE_CALL.match(value)
    return m.group(1) if m else None


def _echo_spans(s: str, a: int, b: int) -> List[Tuple[int, int]]:
    """The PHP inside each `{{ }}` / `{!! !!}` in s[a:b]."""
    out = []
    while True:
        o = s.find('{{', a, b)
        o2 = s.find('{!!', a, b)
        if o2 >= 0 and (o < 0 or o2 < o):
            o, opener, closer = o2, 3, '!!}'
        else:
            opener, closer = 2, '}}'
        if o < 0:
            return out
        c = s.find(closer, o + opener, b)
        if c < 0:
            return out
        out.append((o + opener, c))
        a = c + len(closer)


def _blade_wire_attr(s: str, p: int, emit) -> int:
    """Rewrites a `wire:click="save"` attribute at s[p] into a marker call."""
    m = _WIRE_ATTR.match(s, p)
    if m is None:
        return p + 5
    v0 = m.end()
    close = s.find(m.group(2), v0, min(len(s), v0 + MAX_BLADE_SCAN))
    if close < 0:
        return p + 5
    action = _wire_action(m.group(1), s[v0:close])
    if action is None:
        return p + 5  # the value's `{{ }}` are still rewritten as echoes
    parts: List[Any] = [f"<?php {BLADE_MARKER}wire('{m.group(1)}', '{action}');"]
    for span in _echo_spans(s, v0, close):
        parts.extend([' echo ', span, ';'])
    parts.append(' ?>')
    emit(p, close + 1, parts)
    return close + 1


def _blade_component_tag(s: str, p: int, emit) -> int:
    """
    Rewrites `<x-name ...>` / `<livewire:name ...>` at s[p] into a marker call over
    its PHP attributes; a `wire:` action among them becomes a nested marker call.
    """
    m = _X_TAG_NAME.match(s, p)
    name = m.group(2) if m else ''
    if not name:
        return p + 2
    livewire = m.group(1) == 'livewire:'
    n = len(s)
    stop = min(n, p + MAX_BLADE_SCAN)
    pos = m.end()
    # (a, b) PHP slices, or a `wire:` action marker as (position, literal).
    exprs: List[Tuple[int, Any]] = []
    while True:
        while pos < stop and s[pos].isspace():
            pos += 1
        if pos >= stop:
            return p + 2
        if s[pos] == '>' or s.startswith('/>', pos):
            end = pos + (1 if s[pos] == '>' else 2)
            break
        if s.startswith('{{', pos):
            close = s.find('}}', pos + 2, stop)
            if close < 0:
                return p + 2
            exprs.append((pos + 2, close))
            pos = close + 2
            continue
        am = _X_ATTR_NAME.match(s, pos)
        if am is None:
            return p + 2
        attr = am.group(0)
        pos = am.end()
        if attr.startswith('@') and pos < stop and s[pos] == '(':
            close = _paren_end(s, pos)
            if close < 0:
                return p + 2
            exprs.append((pos + 1, close - 1))
            pos = close
            continue
        k = pos
        while k < stop and s[k].isspace():
            k += 1
        if k >= stop or s[k] != '=':
            continue  # boolean attribute
        k += 1
        while k < stop and s[k].isspace():
            k += 1
        if k < stop and s[k] in '\'"':
            close = s.find(s[k], k + 1, stop)
            if close < 0:
                return p + 2
            v0, v1, pos = k + 1, close, close + 1
        else:
            v0 = k
            while k < stop and not s[k].isspace() and s[k] != '>' and not s.startswith('/>', k):
                k += 1
            v1 = pos = k
        if attr.startswith(':') and not attr.startswith('::'):
            exprs.append((v0, v1))  # `:user="$post->author"` is a PHP expression
        else:
            if attr.startswith('wire:') \
                    and (action := _wire_action(attr[5:], s[v0:v1])) is not None:
                exprs.append((am.start(), f"{BLADE_MARKER}wire('{attr[5:]}', '{action}')"))
            exprs.extend(_echo_spans(s, v0, v1))

    def expr_parts(ex: Tuple[int, Any]) -> List[Any]:
        # A marker literal is preceded by an empty slice at its position: its line.
        return [(ex[0], ex[0]), ex[1]] if isinstance(ex[1], str) else [ex]

    parts: List[Any] = []
    if name in (LIVEWIRE_NON_COMPONENTS if livewire else BLADE_NON_COMPONENTS) \
            or name.startswith('slot:'):
        if not exprs:
            return end
        parts.append('<?php [')
        for k, ex in enumerate(exprs):
            parts.extend(([','] if k else []) + expr_parts(ex))
        parts.append(']; ?>')
    else:
        parts.append(f"<?php {BLADE_MARKER}{'lw' if livewire else 'x'}('{name}'")
        for ex in exprs:
            parts.extend([', '] + expr_parts(ex))
        parts.append('); ?>')
    emit(p, end, parts)
    return end


def app_root(rel: str) -> str:
    """The Laravel application directory a file belongs to (`backend` for `backend/resources/views/a.blade.php`)."""
    parts = rel.replace('\\', '/').split('/')[:-1]
    for i, part in enumerate(parts):
        if part in ('vendor', 'resources'):  # the first one: `resources/views/vendor/mail`
            return '/'.join(parts[:i])
    return _laravel_root(rel)


def _view_names(node: ASTNode, code_bytes: bytes) -> List[str]:
    """View names an argument spells: a literal, or the literals of an array (`includeFirst`)."""
    lit = _string_literal(node, code_bytes)
    if lit is not None:
        return [lit] if VIEW_NAME_RE.match(lit) else []
    if node[0] == 'array_creation_expression':
        out = []
        for el in node[3]:
            if el[0] == 'array_element_initializer' and len(el[3]) == 1:
                v = _string_literal(el[3][0], code_bytes)
                if v is not None and VIEW_NAME_RE.match(v):
                    out.append(v)
        return out
    return []


def view_edge(names: Sequence[str], mode: str, from_fqn: str, raw: str,
              file_rel_path: str, line: int) -> RawEdge:
    """A kind 'view' edge: `names` in lookup order, mode 'view' or 'component'."""
    return RawEdge(
        from_fqn=from_fqn,
        to_fqn=None,
        edge_type='INCLUDES',
        raw_expression=raw,
        file=file_rel_path,
        line=line,
        kind='view',
        method_name=mode,
        via_method=app_root(file_rel_path),
        receiver=tuple(names),
    )


def blade_marker_edges(call: ASTNode, directive: str, from_fqn: str, file_rel_path: str,
                       code_bytes: bytes, line: int) -> List[RawEdge]:
    """Edges of a `__cgm_view_<directive>(...)` marker blade_to_php() wrote."""
    args = _call_arguments(call)
    if directive == 'x':
        name = _string_literal(args[0], code_bytes) if args else None
        if not name:
            return []
        return [view_edge([name], 'component', from_fqn, f'<x-{name}>', file_rel_path, line)]
    if directive == 'lw':
        name = _string_literal(args[0], code_bytes) if args else None
        if not name:
            return []
        return [view_edge([name], 'livewire', from_fqn, f'<livewire:{name}>', file_rel_path,
                          line)]
    if directive == 'wire':
        # `wire:click="save"`: `$this->save()` for the component rendering this view.
        lits = [_string_literal(a, code_bytes) for a in args[:2]]
        if len(lits) < 2 or not lits[0] or not lits[1]:
            return []
        return [RawEdge(from_fqn=from_fqn, to_fqn=None, edge_type='CALLS',
                        raw_expression=f'wire:{lits[0]}="{lits[1]}"', file=file_rel_path,
                        line=line, kind='this_method', method_name=lits[1])]
    arg_node = get_child_by_type(call, 'arguments')
    raw = '@' + directive + (get_text(arg_node, code_bytes) if arg_node else '')
    out = []
    for idx in BLADE_VIEW_DIRECTIVES.get(directive.lower(), ()):
        names = _view_names(args[idx], code_bytes) if idx < len(args) else []
        if names:
            out.append(view_edge(names, 'livewire' if directive.lower() == 'livewire' else 'view',
                                 from_fqn, raw, file_rel_path, line))
    return out


def php_view_edge(call: ASTNode, from_fqn: str, file_rel_path: str, code_bytes: bytes,
                  line: int) -> Optional[RawEdge]:
    """`view('a.b')`, `View::make('a.b')`, `->view('a.b')`: the view its first argument names."""
    args = _call_arguments(call)
    if not args:
        return None
    names = _view_names(args[0], code_bytes)
    if not names:
        return None
    return view_edge(names, 'view', from_fqn, get_text(call, code_bytes), file_rel_path, line)


# Calls whose first argument is a route name: `route('posts.show')`, `to_route()`,
# `redirect()->route()`, `URL::signedRoute()`, Livewire's `$this->redirectRoute()`.
# `->route()` on anything else is not one (`$request->route('post')` is a parameter).
ROUTE_NAME_FUNCTIONS = frozenset(('route', 'to_route'))
ROUTE_NAME_METHODS = frozenset(('route', 'signedroute', 'temporarysignedroute'))
ROUTE_NAME_RECEIVERS = frozenset(('redirect', 'url', 'to_route'))
ROUTE_NAME_FACADES = frozenset(('redirect', 'url', 'illuminate\\support\\facades\\redirect',
                                'illuminate\\support\\facades\\url'))
ROUTE_NAME_RE = re.compile(r'^[\w.:-]+$')


def route_name_edge(call: ASTNode, via: str, from_fqn: str, file_rel_path: str,
                    code_bytes: bytes, line: int) -> Optional[RawEdge]:
    """A kind 'route_name' edge for a call whose first argument is a literal route name."""
    args = _call_arguments(call)
    name = _string_literal(args[0], code_bytes) if args else None
    if not name or not ROUTE_NAME_RE.match(name):
        return None
    return RawEdge(
        from_fqn=from_fqn,
        to_fqn=None,
        edge_type='ROUTE',
        raw_expression=get_text(call, code_bytes),
        file=file_rel_path,
        line=line,
        kind='route_name',
        method_name=name,
        via_method=via,
    )


@dataclass(frozen=True)
class TypeScope:
    """What receiver_desc() needs at a call site, bundled for the view-data helpers."""
    code_bytes: bytes
    line_offsets: List[int]
    current_class: Optional[str]
    current_ns: str
    aliases: Dict[str, str]
    param_types: Dict[str, str]
    var_types: Dict[str, List[Tuple[int, Tuple]]]
    prop_types: Dict[str, str]
    from_fqn: str
    file_rel_path: str

    def desc(self, node: ASTNode) -> Optional[Tuple]:
        return receiver_desc(node, self.code_bytes, self.line_offsets, self.current_class,
                             self.param_types, self.var_types, self.prop_types)


# What a view is rendered with. Each site is a `bindings` row of kind
# 'view_data' -- abstract: the view names as JSON, concrete: a JSON payload --
# because pass 2 types a view's variables from every file that renders it, also
# in --incremental. Data `None` is data cgm cannot read (`view('x', $data)`).
# The view object a composer's `compose()` receives.
VIEW_OBJECT_CLASSES = frozenset(('Illuminate\\View\\View', 'Illuminate\\Contracts\\View\\View'))
VIEW_INHERIT_DIRECTIVES = frozenset(('include', 'includeif', 'includewhen', 'includeunless',
                                     'includefirst', 'extends', 'extendsfirst'))
# directive -> (index of the view argument, index of the data argument or None)
BLADE_DATA_ARGS = {
    'include': (0, 1), 'includeif': (0, 1), 'includewhen': (1, 2), 'includeunless': (1, 2),
    'includefirst': (0, 1), 'extends': (0, None), 'extendsfirst': (0, None),
    'component': (0, 1), 'componentfirst': (0, 1),
}


def view_data_row(names: Sequence[str], data: Optional[List[Tuple[str, Optional[Tuple]]]],
                  inherit: bool, scope: TypeScope, line: int) -> RawEdge:
    """A 'view_data' binding: the variables `data` passes to the views `names`."""
    payload = {'vars': data or [], 'opaque': data is None, 'inherit': inherit,
               'cls': scope.current_class, 'ns': scope.current_ns, 'aliases': scope.aliases}
    return RawEdge(from_fqn=scope.from_fqn, to_fqn=json.dumps(payload, separators=(',', ':')),
                   edge_type='BINDING', raw_expression=None, file=scope.file_rel_path,
                   line=line, kind='binding', scope_class=json.dumps(list(names)),
                   method_name='view_data')


def view_data_vars(node: Optional[ASTNode], line: int, scope: TypeScope
                   ) -> Optional[List[Tuple[str, Optional[Tuple]]]]:
    """
    ('$name', descriptor) per variable a data argument passes: an array literal
    with literal keys, or `compact('a', 'b')`. None when it cannot be read.
    """
    if node is None:
        return []
    code = scope.code_bytes
    if node[0] == 'array_creation_expression':
        out = []
        for el in node[3]:
            if el[0] in ('[', ']', ',', 'array', '(', ')'):
                continue
            if el[0] != 'array_element_initializer' or len(el[3]) != 3 \
                    or el[3][1][0] != '=>':
                return None
            key = _string_literal(el[3][0], code)
            if key is None:
                return None
            out.append(('$' + key, scope.desc(el[3][2])))
        return out
    if node[0] == 'function_call_expression' and node[3] \
            and get_text(node[3][0], code).lstrip('\\').lower() == 'compact':
        names: List[str] = []
        for arg in _call_arguments(node):
            lit = _string_literal(arg, code)
            if lit is not None:
                names.append(lit)
            elif arg[0] == 'array_creation_expression':
                for el in arg[3]:
                    if el[0] == 'array_element_initializer' and len(el[3]) == 1 \
                            and (v := _string_literal(el[3][0], code)) is not None:
                        names.append(v)
                    elif el[0] not in ('[', ']', ',', 'array', '(', ')'):
                        return None
            else:
                return None
        return [('$' + n, _var_desc('$' + n, line, scope.param_types, scope.var_types))
                for n in names]
    return None


def php_view_data(call: ASTNode, data_index: int, scope: TypeScope, line: int
                  ) -> Optional[RawEdge]:
    """`view('a', [...])`, `View::make('a', compact(...))`, `->view('a', $data)`."""
    args = _call_arguments(call)
    names = _view_names(args[0], scope.code_bytes) if args else []
    if not names or len(args) <= data_index:
        return None
    return view_data_row(names, view_data_vars(args[data_index], line, scope), False,
                         scope, line)


def livewire_view_row(ve: RawEdge, scope: TypeScope) -> Optional[RawEdge]:
    """
    `view('livewire.x')` in a class's `render()`: a 'livewire_view' binding, class ->
    view names (JSON). Pass 2 keeps the rows of Livewire components.
    """
    if not scope.current_class or not ve.from_fqn.endswith('::render'):
        return None
    return _view_registration('livewire_view', scope.current_class,
                              json.dumps(list(ve.receiver or ())), ve.from_fqn, ve.file, ve.line)


# placeholders in a 'form_template' name: the object's class, a property's default.
TEMPLATE_RUNTIME_CLASS = '\x00'
TEMPLATE_PROP = '\x01'


def _template_name_value(node: ASTNode, class_fqn: str, code: bytes) -> Optional[str]:
    """A template name written in place: a literal, `self::class` / `__CLASS__`, the runtime
    class (`get_class($this)`, `static::class`: TEMPLATE_RUNTIME_CLASS), or a concatenation of
    those (`'npi/' . self::class`); or `$this->prop` alone (TEMPLATE_PROP + its name, the
    property's default). None for anything computed."""
    if node[0] in ('string', 'encapsed_string'):
        return _string_literal(node, code)
    if node[0] == 'function_call_expression' and node[3] and \
            get_text(node[3][0], code).lower() == 'get_class':
        args = _call_arguments(node)
        return TEMPLATE_RUNTIME_CLASS if args and get_text(args[0], code) == '$this' else None
    if node[0] == 'class_constant_access_expression' and node[3] and \
            get_text(node[3][0], code).lower() == 'static' and \
            get_text(node[3][-1], code).lower() == 'class':
        return TEMPLATE_RUNTIME_CLASS
    if node[0] == 'member_access_expression' and len(node[3]) >= 3 and \
            get_text(node[3][0], code) == '$this' and node[3][-1][0] == 'name':
        return TEMPLATE_PROP + get_text(node[3][-1], code)
    if node[0] == 'class_constant_access_expression' and node[3] and \
            get_text(node[3][0], code).lower() == 'self' and \
            get_text(node[3][-1], code).lower() == 'class':
        return class_fqn
    if node[0] == 'name' and get_text(node, code) == '__CLASS__':
        return class_fqn
    if node[0] == 'binary_expression' and len(node[3]) == 3 and node[3][1][0] == '.':
        left = _template_name_value(node[3][0], class_fqn, code)
        right = _template_name_value(node[3][2], class_fqn, code)
        if left is None or right is None or TEMPLATE_PROP in left + right:
            return None
        return left + right
    if node[0] == 'parenthesized_expression' and len(node[3]) == 3:
        return _template_name_value(node[3][1], class_fqn, code)
    return None


def form_template_row(method: ASTNode, body: ASTNode, class_fqn: str, from_fqn: str,
                      file_rel_path: str, code: bytes, line: int) -> RawEdge:
    """
    the templates a class's `getTemplate()` loads, as a 'form_template' binding
    (class -> JSON {names, self, inherit}). `names`: what `parent::getTemplate(...)` or
    `new Template(...)` is given in place (_template_name_value), and the first parameter's
    default when that parameter is passed on; `self`: the runtime class name is used
    elsewhere in the body (`$name = get_class($this)`); `inherit`: `parent::getTemplate()` gets no name
    of its own, so the parent's rule applies to the same object.
    """
    params = get_child_by_type(method, 'formal_parameters')
    first = next((p for p in (params[3] if params else ())
                  if p[0] == 'simple_parameter'), None)
    param, default = None, None
    if first is not None:
        var = get_child_by_type(first, 'variable_name')
        param = get_text(var, code) if var else None
        after_eq = False
        for c in first[3]:
            if c[0] == '=':
                after_eq = True
            elif after_eq:
                default = _template_name_value(c, class_fqn, code)
    names: Set[str] = set()
    uses_self = inherit = False
    stack = [body]
    while stack:
        n = stack.pop()
        t = n[0]
        if t == 'function_call_expression' and n[3] and \
                get_text(n[3][0], code).lower() == 'get_class':
            args = _call_arguments(n)
            uses_self |= not args or get_text(args[0], code) == '$this'
        elif t == 'class_constant_access_expression' and n[3] and \
                get_text(n[3][0], code).lower() == 'static' and \
                get_text(n[3][-1], code).lower() == 'class':
            uses_self = True
        loads = None
        if t == 'scoped_call_expression' and len(n[3]) >= 3 and \
                get_text(n[3][0], code).lower() == 'parent' and \
                get_text(n[3][2], code).lower() == 'gettemplate':
            loads = 'parent'
        elif t == 'object_creation_expression' and len(n[3]) >= 2 and \
                n[3][1][0] in ('name', 'qualified_name') and \
                get_text(n[3][1], code).rpartition('\\')[2] == 'Template':
            loads = 'new'
        if loads is not None:
            args = _call_arguments(n)
            value = _template_name_value(args[0], class_fqn, code) if args else None
            if value is not None:
                names.add(value)
                stack.extend(c for c in n[3] if c[0] != 'arguments')
                continue
            if args and get_text(args[0], code) == 'null':
                inherit |= loads == 'parent'
            elif not args or (param is not None and param in get_text(args[0], code)):
                # The parameter (or nothing) is passed on: its default, else whatever the
                # parent makes of no name. `new Template($this->versioned($name))` too.
                if default is not None:
                    names.add(default)
                elif loads == 'parent':
                    inherit = True
        stack.extend(n[3])
    spec = json.dumps({'names': sorted(names), 'self': uses_self, 'inherit': inherit},
                      sort_keys=True)
    return _view_registration('form_template', class_fqn, spec, from_fqn, file_rel_path, line)


def event_method_row(method: ASTNode, body: ASTNode, class_fqn: str, from_fqn: str,
                     file_rel_path: str, code: bytes, line: int) -> Optional[RawEdge]:
    """
    `handleRequest($event)` building a method name from the event (`$handler = 'on' .
    ucfirst($event); $this->$handler()`): an 'event_method' binding,
    class -> the prefix. Pass 2 sends a form event to `on<Event>` too.
    """
    params = get_child_by_type(method, 'formal_parameters')
    first = next((p for p in (params[3] if params else ())
                  if p[0] == 'simple_parameter'), None)
    var = get_child_by_type(first, 'variable_name') if first is not None else None
    if var is None:
        return None
    param = get_text(var, code)
    stack = [body]
    while stack:
        n = stack.pop()
        if n[0] == 'binary_expression' and len(n[3]) == 3 and n[3][1][0] == '.':
            prefix = _string_literal(n[3][0], code)
            right = n[3][2]
            if prefix and right[0] == 'function_call_expression' and right[3] and \
                    get_text(right[3][0], code).lower() == 'ucfirst' and \
                    [get_text(a, code) for a in _call_arguments(right)] == [param]:
                return _view_registration('event_method', class_fqn, prefix, from_fqn,
                                          file_rel_path, line)
        stack.extend(n[3])
    return None


def _is_with_name(m_name: str) -> bool:
    return m_name == 'with' or (len(m_name) > 4 and m_name.startswith('with')
                                and m_name[4].isupper())


def view_with_data(call: ASTNode, m_name: str, scope: TypeScope, line: int
                   ) -> Optional[RawEdge]:
    """`view('a')->with('post', $post)`, `->with([...])`, `->withPost($post)`."""
    code = scope.code_bytes
    base = call[3][0] if call[3] else None
    while base is not None and base[0] == 'member_call_expression' \
            and _is_with_name(_call_name_after(base, '->', code) or ''):
        base = base[3][0] if base[3] else None
    if base is None:
        return None
    if base[0] == 'variable_name':
        # `$view->with()` in a composer's `compose(View $view)`: data for the views
        # the composer is registered for (see view_composer_rows).
        written = _param_class(scope.param_types, get_text(base, code))
        if not scope.current_class or not written \
                or qualify_type_name(written, scope.current_ns, scope.aliases).lstrip('\\') \
                not in VIEW_OBJECT_CLASSES:
            return None
        ok = False
    elif base[0] == 'function_call_expression':
        ok = base[3] and get_text(base[3][0], code).lstrip('\\').lower() == 'view'
    elif base[0] == 'scoped_call_expression':
        ok = base[3] and get_text(base[3][0], code).lstrip('\\').lower() in VIEW_FACADES \
            and (_call_name_after(base, '::', code) or '').lower() in ('make', 'first')
    elif base[0] == 'member_call_expression':
        ok = (_call_name_after(base, '->', code) or '').lower() in ('view', 'markdown')
    else:
        ok = False
    if ok:
        base_args = _call_arguments(base)
        names = _view_names(base_args[0], code) if base_args else []
    else:
        names = ['@' + scope.current_class] if base[0] == 'variable_name' else []
    if not names:
        return None
    args = _call_arguments(call)
    if m_name == 'with':
        if len(args) >= 2:
            key = _string_literal(args[0], code)
            data = [('$' + key, scope.desc(args[1]))] if key is not None else None
        else:
            data = view_data_vars(args[0], line, scope) if args else []
    else:
        var = m_name[4].lower() + m_name[5:]
        data = [('$' + var, scope.desc(args[0]) if args else None)]
    return view_data_row(names, data, False, scope, line)


def view_composer_rows(call: ASTNode, method: str, scope: TypeScope, line: int
                       ) -> List[RawEdge]:
    """
    `View::composer('a.b', AComposer::class)` (and `creator`, a list or `*`
    patterns of views): 'view_composer' rows, view pattern -> composer class.
    `View::share('k', $v)`: a 'view_data' row for every view (names `['*']`).
    """
    args = _call_arguments(call)
    code = scope.code_bytes
    if method == 'share':
        if len(args) >= 2:
            key = _string_literal(args[0], code)
            data = [('$' + key, scope.desc(args[1]))] if key is not None else None
        else:
            data = view_data_vars(args[0], line, scope) if args else []
        return [view_data_row(['*'], data, False, scope, line)]
    if len(args) < 2:
        return []
    patterns = []
    lit = _string_literal(args[0], code)
    if lit is not None:
        patterns.append(lit)
    elif args[0][0] == 'array_creation_expression':
        for el in args[0][3]:
            if el[0] == 'array_element_initializer' and len(el[3]) == 1 \
                    and (v := _string_literal(el[3][0], code)) is not None:
                patterns.append(v)
    cls = _class_const_name(args[1], code) or _string_literal(args[1], code)
    if not cls or cls in ('self', 'static'):
        return []
    cls = qualify_type_name(cls, scope.current_ns, scope.aliases).lstrip('\\')
    return [_view_registration('view_composer', pat.replace('/', '.'), cls, scope.from_fqn,
                               scope.file_rel_path, line) for pat in patterns]


def blade_marker_data(call: ASTNode, directive: str, scope: TypeScope, line: int
                      ) -> Optional[RawEdge]:
    """
    What `@include`/`@extends`/`@component`/`@each` pass the view they render. An
    include or a layout also sees every variable of the view rendering it: the
    variables assigned here at this line are recorded, the rest is the parent's.
    """
    d = directive.lower()
    args = _call_arguments(call)
    if d == 'each':
        names = _view_names(args[0], scope.code_bytes) if args else []
        item = _string_literal(args[2], scope.code_bytes) if len(args) > 2 else None
        if not names or not item:
            return None
        items = scope.desc(args[1])
        return view_data_row(names, [('$' + item, ('elem', items, None) if items else None)],
                             False, scope, line)
    spec = BLADE_DATA_ARGS.get(d)
    if spec is None or len(args) <= spec[0]:
        return None
    names = _view_names(args[spec[0]], scope.code_bytes)
    if not names:
        return None
    explicit = view_data_vars(args[spec[1]] if spec[1] is not None and spec[1] < len(args)
                              else None, line, scope)
    inherit = d in VIEW_INHERIT_DIRECTIVES
    if not inherit:
        return view_data_row(names, explicit, False, scope, line)
    data: Dict[str, Optional[Tuple]] = {}
    for var in scope.var_types:
        desc = _var_desc(var, line, {}, scope.var_types)
        if desc is not None:
            data[var] = desc
    if explicit is None:
        return view_data_row(names, None, True, scope, line)
    data.update(explicit)
    return view_data_row(names, sorted(data.items()), True, scope, line)


def _static_path(node: ASTNode, code_bytes: bytes, file_rel_path: str,
                 depth: int = 0) -> Optional[str]:
    """
    A directory expression evaluated to a project-relative path, or None:
    literals joined with `.`, `__DIR__`, `dirname()`, `realpath()` and the path
    helpers (`resource_path('views/x')`). The value must start at one of those
    anchors -- an absolute literal is a path on someone else's machine.
    """
    v = _path_expr(node, code_bytes, file_rel_path, depth)
    if v is None or not v.startswith('\0') or '\0' in v[1:]:
        return None
    p = posixpath.normpath(v[1:] or '.')
    if p == '..' or p.startswith('../') or p.startswith('/'):
        return None
    return '' if p == '.' else p


def _path_expr(node: ASTNode, code_bytes: bytes, file_rel_path: str,
               depth: int) -> Optional[str]:
    if depth > 8:
        return None
    t = node[0]
    if t in ('string', 'encapsed_string'):
        return _string_literal(node, code_bytes)
    if t == 'parenthesized_expression' and len(node[3]) == 3:
        return _path_expr(node[3][1], code_bytes, file_rel_path, depth + 1)
    if t == 'binary_expression' and len(node[3]) == 3 and get_text(node[3][1], code_bytes) == '.':
        a = _path_expr(node[3][0], code_bytes, file_rel_path, depth + 1)
        b = _path_expr(node[3][2], code_bytes, file_rel_path, depth + 1)
        return None if a is None or b is None else a + b
    if t == 'name' and get_text(node, code_bytes) == '__DIR__':
        return '\0' + posixpath_dirname(file_rel_path.replace('\\', '/'))
    if t == 'function_call_expression' and node[3]:
        fname = get_text(node[3][0], code_bytes).lstrip('\\').lower()
        args = _call_arguments(node)
        if fname in PATH_HELPERS:
            sub = _path_expr(args[0], code_bytes, file_rel_path, depth + 1) if args else ''
            if sub is None or sub.startswith('\0'):
                return None
            base = posixpath.join(app_root(file_rel_path), PATH_HELPERS[fname])
            return '\0' + base + ('/' + sub if sub else '')
        if fname == 'realpath' and args:
            return _path_expr(args[0], code_bytes, file_rel_path, depth + 1)
        if fname == 'dirname' and args:
            inner = _path_expr(args[0], code_bytes, file_rel_path, depth + 1)
            levels = 1
            if len(args) > 1:
                lv = get_text(args[1], code_bytes)
                if not lv.isdigit():
                    return None
                levels = int(lv)
            if inner is None or not inner.startswith('\0'):
                return None
            p = posixpath.normpath(inner[1:] or '.')
            for _ in range(levels):
                p = posixpath.dirname(p) if p not in ('', '.') else '..'
            return '\0' + p
    return None


def _view_registration(kind: str, abstract: str, concrete: str, from_fqn: str,
                       file_rel_path: str, line: int) -> RawEdge:
    """A view namespace / component registration, kept in the `bindings` table."""
    return RawEdge(from_fqn=from_fqn, to_fqn=concrete, edge_type='BINDING',
                   raw_expression=None, file=file_rel_path, line=line, kind='binding',
                   scope_class=abstract, method_name=kind)


def view_registration(call: ASTNode, scope: Optional[str], method: str, from_fqn: str,
                      current_ns: str, aliases: Dict[str, str], file_rel_path: str,
                      code_bytes: bytes, line: int) -> Optional[RawEdge]:
    """
    Binding rows for where views and components live:
    - 'view_ns' (namespace -> directory): `$this->loadViewsFrom($dir, 'ns')`,
      `View::addNamespace('ns', $dir)`;
    - 'blade_anon' (prefix, '' for none -> directory): `Blade::anonymousComponentPath($dir, 'p')`,
      `Blade::anonymousComponentNamespace('views.sub', 'p')`;
    - 'blade_ns' (prefix -> PHP namespace): `Blade::componentNamespace('Ns\\Views', 'p')`;
    - 'blade_alias' (tag name -> class): `Blade::component('alert', Alert::class)`.
    `scope` is the static call's class as written, None for a `->` call.
    """
    args = _call_arguments(call)
    m = method.lower()
    sc = (scope or '').lstrip('\\').lower()
    lit = lambda i: _string_literal(args[i], code_bytes) if i < len(args) else None
    path = lambda i: _static_path(args[i], code_bytes, file_rel_path) if i < len(args) else None
    reg = lambda kind, a, c: _view_registration(kind, a, c, from_fqn, file_rel_path, line)
    if m == 'loadviewsfrom' and scope is None:
        d, ns = path(0), lit(1)
        return reg('view_ns', ns, d) if d is not None and ns else None
    if m == 'addnamespace' and (scope is None or sc in VIEW_FACADES):
        ns, d = lit(0), path(1)
        return reg('view_ns', ns, d) if d is not None and ns else None
    if sc not in BLADE_FACADES:
        return None
    if m == 'anonymouscomponentpath':
        d = path(0)
        return reg('blade_anon', lit(1) or '', d) if d is not None else None
    if m == 'anonymouscomponentnamespace':
        sub, prefix = lit(0), lit(1)
        if sub is None:
            return None
        root = posixpath.join(app_root(file_rel_path), 'resources/views')
        return reg('blade_anon', prefix or sub, posixpath.join(root, sub.replace('.', '/')))
    if m == 'componentnamespace':
        ns, prefix = lit(0), lit(1)
        return reg('blade_ns', prefix, ns.strip('\\')) if ns and prefix else None
    if m == 'component' and len(args) >= 2:
        # `component($class, $alias)`; Laravel swaps the two when the alias is the class.
        a, b = args[0], args[1]
        cls_node, alias = (b, lit(0)) if _class_const_name(b, code_bytes) else (a, lit(1))
        cls = _class_const_name(cls_node, code_bytes) or _string_literal(cls_node, code_bytes)
        if not cls or not alias or cls in ('self', 'static'):
            return None
        return reg('blade_alias', alias,
                   qualify_type_name(cls, current_ns, aliases).lstrip('\\'))
    return None


def _studly(word: str) -> str:
    return ''.join(w[:1].upper() + w[1:] for w in re.split(r'[-_\s]+', word) if w)


# ---- Laravel routes -----------------------------------------------------
# A route is a synthetic `route:GET /path` symbol with a ROUTE edge to its action.
# Routes are collected in a step of their own after pass 1, because what a route
# file registers depends on other files: the prefix its mount gives it
# (`RouteServiceProvider`, `bootstrap/app.php`) and the group an `include` of it
# sits in (one file may be included under many controllers).

ROUTE_FACADE_NAMES = frozenset(('route', 'illuminate\\support\\facades\\route'))
ROUTE_VERBS = {'get': ('GET',), 'post': ('POST',), 'put': ('PUT',), 'patch': ('PATCH',),
               'delete': ('DELETE',), 'options': ('OPTIONS',), 'any': ('ANY',)}
ROUTE_GROUP_ATTRS = frozenset(('prefix', 'name', 'as', 'namespace', 'controller',
                               'middleware', 'domain', 'where', 'wherenumber', 'wherealpha',
                               'whereuuid', 'whereulid', 'withoutmiddleware',
                               'scopebindings', 'withoutscopedbindings'))
ROUTE_RESOURCE_VERBS = frozenset(('resource', 'apiresource', 'resources', 'apiresources'))
# (action, verb, path after the resource name; '{}' is the resource parameter)
ROUTE_RESOURCE_ACTIONS = (
    ('index', 'GET', ''), ('create', 'GET', '/create'), ('store', 'POST', ''),
    ('show', 'GET', '/{}'), ('edit', 'GET', '/{}/edit'), ('update', 'PUT', '/{}'),
    ('update', 'PATCH', '/{}'), ('destroy', 'DELETE', '/{}'),
)
ROUTE_API_SKIPPED = frozenset(('create', 'edit'))
ROUTE_MOUNT_SUFFIXES = ('bootstrap/app.php',)
ROUTE_PROVIDER_SUFFIX = 'RouteServiceProvider.php'
# `protected $namespace = 'App\\Http\\Controllers';` -- Laravel 8+ ships it commented out.
ROUTE_NAMESPACE_PROP = re.compile(
    r'^[ \t]*(?:(?:public|protected|private|static)\s+)+(?:\??string\s+)?\$namespace\s*=\s*'
    r'[\'"]([^\'"]*)[\'"]', re.M)
MAX_ROUTE_INCLUDE_DEPTH = 16
# `GET /posts/{post} name=posts.show ...` -- what RouteCollector._add writes.
ROUTE_SIGNATURE_NAME = re.compile(r'(\S+) (\S+) name=(\S+)')
MAX_ROUTE_SIGNATURE_CHARS = 300
_UNCOUNTABLE = frozenset(('news', 'data', 'media', 'feedback', 'information', 'equipment',
                          'series', 'species', 'metadata'))


def _singular(word: str) -> str:
    """Laravel's resource parameter name (`Str::singular`), for the common English cases."""
    lowered = word.lower()
    if lowered in _UNCOUNTABLE:
        return word
    if lowered.endswith('ies') and len(word) > 3:
        return word[:-3] + 'y'
    if lowered.endswith(('sses', 'shes', 'ches', 'xes', 'zes', 'iases')) \
            or (lowered.endswith('uses') and lowered[-5:-4] not in ('a', 'o', 'c', '')):
        return word[:-2]  # statuses, bonuses, aliases -- but houses, causes, excuses
    if lowered.endswith('s') and not lowered.endswith('ss') and len(word) > 1:
        return word[:-1]
    return word


def _join_uri(*parts: str) -> str:
    """Laravel's prefix + uri join: segments trimmed of slashes, one leading slash."""
    return '/' + '/'.join(p.strip('/') for p in parts if p and p.strip('/'))


@dataclass(frozen=True)
class RouteContext:
    """Group attributes in force where a route is registered."""
    prefix: str = ''
    name: str = ''
    namespace: str = ''
    controller: Optional[str] = None  # FQN without a leading backslash
    middleware: Tuple[str, ...] = ()
    via: Optional[str] = None         # `routes/dashboard.php:30` for an included file


@dataclass
class _RouteFile:
    code: bytes
    root: ASTNode
    line_offsets: List[int]
    file_hash: str
    ns: str
    aliases: Dict[str, str]
    this_namespace: Optional[str]


@dataclass
class RouteResult:
    symbols: List[Symbol]
    raw_edges: List[RawEdge]


def _is_route_candidate(rel: str) -> bool:
    parts = rel.replace('\\', '/').split('/')
    return 'vendor' not in parts[:-1] and 'routes' in parts[:-1]


def _is_route_mount(rel: str) -> bool:
    norm = rel.replace('\\', '/')
    if 'vendor' in norm.split('/')[:-1]:
        return False
    return norm.endswith(ROUTE_PROVIDER_SUFFIX) and '/Providers/' in '/' + norm \
        or any(norm == s or norm.endswith('/' + s) for s in ROUTE_MOUNT_SUFFIXES)


def _laravel_root(rel: str) -> str:
    """The application directory `base_path()` means for a file (`backend` for `backend/routes/x.php`)."""
    parts = rel.replace('\\', '/').split('/')[:-1]
    best = -1
    for marker in ('routes', 'app', 'bootstrap'):
        for i in range(len(parts) - 1, best, -1):
            if parts[i] == marker:
                best = i
                break
    return '/'.join(parts[:best]) if best >= 0 else ''


class RouteCollector:
    """Walks route files from their mounts, carrying group attributes into includes."""

    def __init__(self, target_path: str, php_files: List[str], indexed_at: str):
        self.target_path = target_path
        self.indexed_at = indexed_at
        self.abs_by_rel: Dict[str, str] = {}
        for f in php_files:
            self.abs_by_rel[os.path.relpath(f, target_path).replace('\\', '/')] = f
        self.engine: Optional[PHPParserEngine] = None
        self.files: Dict[str, Optional[_RouteFile]] = {}
        self.reached: Set[str] = set()
        self.stack: List[str] = []
        self.symbols: List[Symbol] = []
        self.raw_edges: List[RawEdge] = []

    def run(self) -> RouteResult:
        rels = sorted(self.abs_by_rel)
        for rel in (r for r in rels if _is_route_mount(r)):
            self.walk_file(rel, RouteContext(), mount=True)
        for rel in (r for r in rels if _is_route_candidate(r)):
            if rel not in self.reached:
                self.walk_file(rel, RouteContext())
        return RouteResult(self.symbols, self.raw_edges)

    # -- files -------------------------------------------------------------------

    def _load(self, rel: str) -> Optional[_RouteFile]:
        if rel in self.files:
            return self.files[rel]
        loaded = None
        try:
            with open(self.abs_by_rel[rel], 'rb') as fp:
                code = fp.read()
            if self.engine is None:
                self.engine = PHPParserEngine()
            root, _ = self.engine.parse_to_py_tree(code)
            ns = ''
            use_nodes: List[ASTNode] = []
            for child in root[3]:
                if child[0] == 'namespace_definition':
                    name_node = get_child_by_type(child, 'namespace_name')
                    ns = get_text(name_node, code).lstrip('\\') if name_node else ''
                    body = get_child_by_type(child, 'compound_statement')
                    use_nodes.extend(c for c in (body[3] if body else [])
                                     if c[0] == 'namespace_use_declaration')
                elif child[0] == 'namespace_use_declaration':
                    use_nodes.append(child)
            this_ns = None
            if rel.endswith(ROUTE_PROVIDER_SUFFIX):
                m = ROUTE_NAMESPACE_PROP.search(code.decode('utf-8', 'replace'))
                this_ns = m.group(1).replace('\\\\', '\\') if m else None
            loaded = _RouteFile(code, root, build_line_offsets(code),
                                hashlib.sha256(code).hexdigest(), ns,
                                extract_uses_from_block(use_nodes, code), this_ns)
        except (OSError, KeyError):
            loaded = None
        self.files[rel] = loaded
        return loaded

    def walk_file(self, rel: str, ctx: RouteContext, mount: bool = False) -> None:
        if rel in self.stack or len(self.stack) >= MAX_ROUTE_INCLUDE_DEPTH:
            return
        rf = self._load(rel)
        if rf is None:
            return
        if not mount:
            self.reached.add(rel)
        self.stack.append(rel)
        self._walk(rf.root, ctx, rel, rf)
        self.stack.pop()

    def _path_value(self, node: ASTNode, rel: str, rf: _RouteFile) -> Optional[str]:
        """`__DIR__.'/x.php'`, `base_path('routes/x.php')`, ... as '/'-rooted text, or None."""
        t = node[0]
        if t == 'parenthesized_expression' and len(node[3]) == 3:
            return self._path_value(node[3][1], rel, rf)
        s = _string_literal(node, rf.code)
        if s is not None:
            return s
        if t == 'name' and get_text(node, rf.code) == '__DIR__':
            return '/' + posixpath_dirname(rel)
        if t == 'binary_expression' and len(node[3]) == 3 and node[3][1][0] == '.':
            left = self._path_value(node[3][0], rel, rf)
            right = self._path_value(node[3][2], rel, rf)
            return left + right if left is not None and right is not None else None
        if t == 'function_call_expression' and node[3]:
            fn = get_text(node[3][0], rf.code).lstrip('\\').lower()
            args = _call_arguments(node)
            if fn == 'base_path':
                sub = self._path_value(args[0], rel, rf) if args else ''
                if sub is None:
                    return None
                return '/' + '/'.join(p for p in (_laravel_root(rel), sub.lstrip('/')) if p)
            if fn == 'dirname' and len(args) == 1:
                inner = self._path_value(args[0], rel, rf)
                return posixpath_dirname(inner) if inner is not None else None
        return None

    def _target_file(self, node: ASTNode, rel: str, rf: _RouteFile) -> Optional[str]:
        value = self._path_value(node, rel, rf)
        if value is None or not value.startswith('/'):
            return None
        norm = os.path.normpath(value).replace('\\', '/').lstrip('/')
        return norm if norm in self.abs_by_rel else None

    # -- walking -----------------------------------------------------------------

    def _walk(self, node: ASTNode, ctx: RouteContext, rel: str, rf: _RouteFile) -> None:
        stack = [node]
        while stack:
            n = stack.pop()
            t = n[0]
            if t in ('scoped_call_expression', 'member_call_expression'):
                chain = self._route_chain(n, rf)
                if chain is not None:
                    self._handle_chain(chain, n, ctx, rel, rf)
                    continue
                if t == 'member_call_expression' and self._member_name(n, rf) == 'withrouting':
                    self._with_routing(n, rel, rf)
                    continue
            elif t in INCLUDE_NODE_TYPES and len(n[3]) >= 2:
                target = self._target_file(n[3][-1], rel, rf)
                if target is not None:
                    self.walk_file(target, self._via(ctx, n, rel, rf))
                continue
            stack.extend(reversed(n[3]))

    def _via(self, ctx: RouteContext, node: ASTNode, rel: str, rf: _RouteFile) -> RouteContext:
        if ctx == RouteContext():
            return ctx
        return replace(ctx, via=f"{rel}:{get_line(node[1], rf.line_offsets)}")

    @staticmethod
    def _member_name(node: ASTNode, rf: _RouteFile) -> Optional[str]:
        saw = False
        for c in node[3]:
            if c[0] in ('->', '?->', '::'):
                saw = True
            elif saw and c[0] == 'name':
                return get_text(c, rf.code).lower()
            elif saw:
                return None
        return None

    def _route_chain(self, node: ASTNode, rf: _RouteFile
                     ) -> Optional[List[Tuple[str, List[ASTNode]]]]:
        """`Route::a(..)->b(..)` as [('a', args), ('b', args)], or None for anything else."""
        chain: List[Tuple[str, List[ASTNode]]] = []
        n = node
        while n[0] == 'member_call_expression':
            name = self._member_name(n, rf)
            if name is None:
                return None
            chain.append((name, _call_arguments(n)))
            n = n[3][0]
        if n[0] != 'scoped_call_expression' or not n[3]:
            return None
        cls = get_text(n[3][0], rf.code)
        resolved = rf.aliases.get(cls) or next(
            (v for k, v in rf.aliases.items() if k.lower() == cls.lower()), cls)
        if resolved.lstrip('\\').lower() not in ROUTE_FACADE_NAMES:
            return None
        name = self._member_name(n, rf)
        if name is None:
            return None
        chain.append((name, _call_arguments(n)))
        chain.reverse()
        return chain

    def _with_routing(self, node: ASTNode, rel: str, rf: _RouteFile) -> None:
        """Laravel 11+ `->withRouting(web: ..., api: ..., apiPrefix: ..., then: fn)`."""
        args = get_child_by_type(node, 'arguments')
        named: Dict[str, ASTNode] = {}
        for a in (args[3] if args else []):
            if a[0] == 'argument' and len(a[3]) == 3 and a[3][0][0] == 'name':
                named[get_text(a[3][0], rf.code)] = a[3][2]
        api_prefix = 'api'
        if 'apiPrefix' in named:
            api_prefix = _string_literal(named['apiPrefix'], rf.code) or ''
        for key, prefix in (('web', ''), ('api', api_prefix)):
            if key in named:
                target = self._target_file(named[key], rel, rf)
                if target is not None:
                    self.walk_file(target, RouteContext(prefix=prefix))
        for key in ('then', 'using'):
            if key in named:
                self._walk(named[key], RouteContext(), rel, rf)

    # -- group attributes --------------------------------------------------------

    def _strings(self, node: Optional[ASTNode], rf: _RouteFile) -> List[str]:
        if node is None:
            return []
        s = _string_literal(node, rf.code)
        if s is not None:
            return [s]
        if node[0] == 'array_creation_expression':
            out = []
            for el in node[3]:
                if el[0] == 'array_element_initializer' and len(el[3]) == 1:
                    v = _string_literal(el[3][0], rf.code)
                    if v is not None:
                        out.append(v)
            return out
        return []

    def _class_name(self, node: ASTNode, rf: _RouteFile) -> Optional[str]:
        """FQN (no leading backslash) of `Foo::class` or a class-name string."""
        written = _class_const_name(node, rf.code)
        if written is not None:
            return qualify_type_name(written, rf.ns, rf.aliases).lstrip('\\')
        s = _string_literal(node, rf.code)
        return s.lstrip('\\') if s and '$' not in s else None

    def _segment(self, node: Optional[ASTNode], rf: _RouteFile) -> str:
        """A prefix or URI argument; a computed one is kept as `{expr}`."""
        if node is None:
            return ''
        s = _string_literal(node, rf.code)
        if s is not None:
            return s
        return '{' + _compact_expression(get_text(node, rf.code), 60) + '}'

    def _apply(self, ctx: RouteContext, attr: str, value: Optional[ASTNode],
               rf: _RouteFile) -> RouteContext:
        if attr == 'prefix':
            return replace(ctx, prefix=_join_uri(ctx.prefix, self._segment(value, rf)))
        if attr in ('name', 'as'):
            s = _string_literal(value, rf.code) if value is not None else None
            return replace(ctx, name=ctx.name + s) if s else ctx
        if attr == 'namespace':
            ns = None
            if value is not None:
                ns = _string_literal(value, rf.code)
                if ns is None and value[0] == 'member_access_expression' \
                        and get_text(value, rf.code).replace(' ', '') == '$this->namespace':
                    ns = rf.this_namespace
            if not ns:
                return ctx
            if ns.startswith('\\') or not ctx.namespace:
                return replace(ctx, namespace=ns.strip('\\'))
            return replace(ctx, namespace=f"{ctx.namespace}\\{ns.strip(chr(92))}")
        if attr == 'controller':
            cls = self._class_name(value, rf) if value is not None else None
            return replace(ctx, controller=cls) if cls else ctx
        if attr == 'middleware':
            return replace(ctx, middleware=ctx.middleware + tuple(self._strings(value, rf)))
        return ctx

    def _apply_array(self, ctx: RouteContext, array: ASTNode, rf: _RouteFile) -> RouteContext:
        for key, value in _array_pairs(array):
            k = _string_literal(key, rf.code)
            if k:
                ctx = self._apply(ctx, k.lower(), value, rf)
        return ctx

    def _handle_chain(self, chain: List[Tuple[str, List[ASTNode]]], node: ASTNode,
                      ctx: RouteContext, rel: str, rf: _RouteFile) -> None:
        for i, (method, args) in enumerate(chain):
            if method in ROUTE_GROUP_ATTRS:
                if method == 'middleware' and len(args) > 1:
                    ctx = replace(ctx, middleware=ctx.middleware + tuple(
                        s for a in args for s in self._strings(a, rf)))
                else:
                    ctx = self._apply(ctx, method, args[0] if args else None, rf)
                continue
            if method == 'group':
                if len(args) >= 2 and args[0][0] == 'array_creation_expression':
                    ctx = self._apply_array(ctx, args[0], rf)
                if not args:
                    return
                body = args[-1]
                if body[0] in ('anonymous_function', 'arrow_function'):
                    inner = get_child_by_type(body, 'compound_statement') or body[3][-1]
                    self._walk(inner, ctx, rel, rf)
                else:
                    target = self._target_file(body, rel, rf)
                    if target is not None:
                        self.walk_file(target, self._via(ctx, node, rel, rf))
                return
            self._register(method, args, chain[i + 1:], node, ctx, rel, rf)
            return

    # -- routes ------------------------------------------------------------------

    def _register(self, verb: str, args: List[ASTNode],
                  modifiers: List[Tuple[str, List[ASTNode]]], node: ASTNode,
                  ctx: RouteContext, rel: str, rf: _RouteFile) -> None:
        mods: Dict[str, List[ASTNode]] = {}
        for m, a in modifiers:
            mods.setdefault(m, []).extend(a)
        name = None
        named = mods.get('name') or []
        action = args[-1] if args and args[-1][0] == 'array_creation_expression' else None
        for key, value in (_array_pairs(action) if action is not None else []):
            if _string_literal(key, rf.code) == 'as':
                named = named or [value]
        if named:
            s = _string_literal(named[0], rf.code)
            name = ctx.name + s if s else None
        middleware = ctx.middleware + tuple(s for a in mods.get('middleware', [])
                                            for s in self._strings(a, rf))
        if verb in ROUTE_VERBS:
            if not args:
                return
            self._add(ROUTE_VERBS[verb], self._segment(args[0], rf),
                      args[1] if len(args) > 1 else None, name, middleware, node, ctx, rel, rf)
        elif verb == 'match' and len(args) >= 2:
            verbs = tuple(v.upper() for v in self._strings(args[0], rf))
            if verbs:
                self._add(verbs, self._segment(args[1], rf), args[2] if len(args) > 2 else None,
                          name, middleware, node, ctx, rel, rf)
        elif verb == 'view' and len(args) >= 2:
            view = _string_literal(args[1], rf.code)
            self._add(('GET',), self._segment(args[0], rf), None, name, middleware, node, ctx,
                      rel, rf, label=f"view {view!r}" if view else 'view',
                      view=view if view and VIEW_NAME_RE.match(view) else None)
        elif verb in ('redirect', 'permanentredirect') and len(args) >= 2:
            dest = _string_literal(args[1], rf.code)
            self._add(('ANY',), self._segment(args[0], rf), None, name, middleware, node, ctx,
                      rel, rf, label=f"redirect to {dest}" if dest else 'redirect')
        elif verb == 'fallback':
            self._add(('GET',), '{fallbackPlaceholder}', args[0] if args else None, name,
                      middleware, node, ctx, rel, rf)
        elif verb in ROUTE_RESOURCE_VERBS:
            api = verb.startswith('api')
            if verb.endswith('resources'):
                if args and args[0][0] == 'array_creation_expression':
                    for key, value in _array_pairs(args[0]):
                        res = _string_literal(key, rf.code)
                        cls = self._class_name(value, rf)
                        if res and cls:
                            self._resource(res, cls, api, {}, middleware, node, ctx, rel, rf)
            elif len(args) >= 2:
                res = _string_literal(args[0], rf.code)
                cls = self._class_name(args[1], rf)
                if res and cls:
                    self._resource(res, cls, api, mods, middleware, node, ctx, rel, rf)

    def _resource(self, res: str, cls: str, api: bool, mods: Dict[str, List[ASTNode]],
                  middleware: Tuple[str, ...], node: ASTNode, ctx: RouteContext,
                  rel: str, rf: _RouteFile) -> None:
        only = {s.lower() for a in mods.get('only', []) for s in self._strings(a, rf)}
        except_ = {s.lower() for a in mods.get('except', []) for s in self._strings(a, rf)}
        prefix, _, res = res.rpartition('/')
        segments = res.split('.')
        base = ''
        for seg in segments[:-1]:
            base = _join_uri(base, seg, '{' + _singular(seg).replace('-', '_') + '}')
        last = segments[-1]
        base = _join_uri(prefix, base, last)
        param = '{' + _singular(last).replace('-', '_') + '}'
        for action, verb, tail in ROUTE_RESOURCE_ACTIONS:
            if (api and action in ROUTE_API_SKIPPED) or (only and action not in only) \
                    or action in except_:
                continue
            uri = base + tail.replace('{}', param)
            self._add((verb,), uri, None, f"{ctx.name}{res}.{action}", middleware, node, ctx,
                      rel, rf, target=(cls, action))

    def _action(self, node: Optional[ASTNode], ctx: RouteContext, rf: _RouteFile
                ) -> Tuple[Optional[Tuple[str, str]], str]:
        """(controller FQN, method) an action names, and how to describe it."""
        if node is None:
            return None, 'no action'
        if node[0] in ('anonymous_function', 'arrow_function'):
            return None, 'closure'
        s = _string_literal(node, rf.code)
        if s is not None:
            if '@' in s:
                cls, _, method = s.partition('@')
                target = (self._string_class(cls, ctx), method)
            elif ctx.controller:
                target = (ctx.controller, s)
            else:
                target = (self._string_class(s, ctx), '__invoke')
            return target, f"{target[0]}@{target[1]}"
        cls = _class_const_name(node, rf.code)
        if cls is not None:
            fqn = qualify_type_name(cls, rf.ns, rf.aliases).lstrip('\\')
            return (fqn, '__invoke'), f"{fqn}@__invoke"
        if node[0] == 'array_creation_expression':
            pairs = _array_pairs(node)
            for key, value in pairs:
                if _string_literal(key, rf.code) == 'uses':
                    return self._action(value, ctx, rf)
            items = [el[3][0] for el in node[3]
                     if el[0] == 'array_element_initializer' and len(el[3]) == 1]
            if len(items) == 2:
                cls_name = self._class_name(items[0], rf)
                method = _string_literal(items[1], rf.code)
                if cls_name and method:
                    return (cls_name, method), f"{cls_name}@{method}"
            if len(items) == 1 and items[0][0] in ('anonymous_function', 'arrow_function'):
                return None, 'closure'
        return None, _compact_expression(get_text(node, rf.code), 60) or 'unknown action'

    @staticmethod
    def _string_class(name: str, ctx: RouteContext) -> str:
        if name.startswith('\\') or not ctx.namespace:
            return name.lstrip('\\')
        return f"{ctx.namespace}\\{name}"

    def _add(self, verbs: Tuple[str, ...], uri: str, action: Optional[ASTNode],
             name: Optional[str], middleware: Tuple[str, ...], node: ASTNode,
             ctx: RouteContext, rel: str, rf: _RouteFile, label: Optional[str] = None,
             target: Optional[Tuple[str, str]] = None, view: Optional[str] = None) -> None:
        path = _join_uri(ctx.prefix, uri)
        if target is None and label is None:
            target, label = self._action(action, ctx, rf)
        elif target is not None:
            label = f"{target[0]}@{target[1]}"
        line_start = get_line(node[1], rf.line_offsets)
        line_end = get_line(max(node[1], node[2] - 1), rf.line_offsets)
        raw = _compact_expression(get_text(node, rf.code))
        for verb in verbs:
            fqn = f"route:{verb} {path}"
            sig = f"{verb} {path}"
            if name:
                sig += f" name={name}"
            if middleware:
                sig += f" middleware={','.join(middleware)}"
            sig += f" -> {label}"
            if ctx.via:
                sig += f" (via {ctx.via})"
            self.symbols.append(Symbol(
                id=None, fqn=fqn, type='route', file=rel, line_start=line_start,
                line_end=line_end, signature=_compact_expression(sig, MAX_ROUTE_SIGNATURE_CHARS),
                docblock=None, visibility=None, is_static=0, is_abstract=0, parent_class=None,
                file_hash=rf.file_hash, indexed_at=self.indexed_at))
            if target is not None:
                self.raw_edges.append(RawEdge(
                    from_fqn=fqn, to_fqn=None, edge_type='ROUTE', raw_expression=raw,
                    file=rel, line=line_start, kind='route', scope_class=target[0],
                    method_name=target[1]))
            if view is not None:  # `Route::view('/about', 'pages.about')`
                self.raw_edges.append(view_edge([view], 'view', fqn, raw, rel, line_start))


def posixpath_dirname(path: str) -> str:
    return path.replace('\\', '/').rpartition('/')[0]


NITRO_METHODS = frozenset(('get', 'post', 'put', 'patch', 'delete', 'head', 'options',
                           'connect', 'trace'))
_NUXT_PARAM = re.compile(r'\[\[(\w+)\]\]|\[\.\.\.(\w*)\]|\[(\w+)\]')
_NUXT_PAGE_META = re.compile(
    r"""definePageMeta\s*\(\s*\{[^}]*?\bmiddleware\s*:\s*(\[[^\]]*\]|'[^']*'|"[^"]*")""")


def _nuxt_path(parts: List[str]) -> str:
    """File path segments as a route, parameters in Laravel's form: `[id]` is `{id}`,
    `[[id]]` `{id?}`, `[...id]` `{id*}`. `(group)` directories and `index` add nothing."""
    def param(m: 're.Match') -> str:
        if m.group(1):
            return '{' + m.group(1) + '?}'
        if m.group(3):
            return '{' + m.group(3) + '}'
        return '{' + (m.group(2) or '') + '*}'
    kept = [p for p in parts[:-1] if not (p.startswith('(') and p.endswith(')'))]
    if parts[-1] != 'index':
        kept.append(parts[-1])
    return '/' + '/'.join(_NUXT_PARAM.sub(param, p) for p in kept)


def _nuxt_route(rel: str, app: NuxtApp) -> Optional[Tuple[str, str]]:
    """(verb, path) of a page or a server handler, None for any other file."""
    pages = posixpath.join(app.src, 'pages') + '/'
    server = posixpath.join(app.root, 'server') + '/'
    stem = rel.rsplit('.', 1)[0]
    if rel.startswith(pages):
        return 'PAGE', _nuxt_path(_NUXT_COMPONENT_MODE.sub('', stem[len(pages):]).split('/'))
    if rel.startswith(server + 'api/'):
        inner, prefix = stem[len(server) + 4:], ['api']
    elif rel.startswith(server + 'routes/'):
        inner, prefix = stem[len(server) + 7:], []
    else:
        return None
    base, _, method = inner.rpartition('.')
    if method in NITRO_METHODS:
        return method.upper(), _nuxt_path(prefix + base.split('/'))
    return 'ANY', _nuxt_path(prefix + inner.split('/'))


def add_nuxt_routes(routes: RouteResult, target_path: str, files: List[str],
                    indexed_at: str) -> None:
    """`route:` symbols for Nuxt's pages (verb PAGE) and Nitro's server/api and server/routes
    handlers, read from file names; a ROUTE edge reaches the file. They follow Laravel's."""
    for f in files:
        rel = os.path.relpath(f, target_path).replace('\\', '/')
        if not ('/pages/' in '/' + rel or '/server/' in '/' + rel) or js_dialect(rel) is None:
            continue
        app = nuxt_app(target_path, rel)
        route = _nuxt_route(rel, app) if app is not None else None
        if route is None:
            continue
        try:
            with open(f, 'rb') as fp:
                code = fp.read()
        except OSError:
            continue
        verb, path = route
        fqn = f"route:{verb} {path}"
        sig = f"{verb} {path}"
        meta = _NUXT_PAGE_META.search(code.decode('utf-8', 'replace')) if verb == 'PAGE' else None
        if meta:
            sig += f" middleware={','.join(re.findall(r"""[\w-]+(?=['"])""", meta.group(1)))}"
        routes.symbols.append(Symbol(
            id=None, fqn=fqn, type='route', file=rel, line_start=1, line_end=1,
            signature=_compact_expression(f"{sig} -> {rel}", MAX_ROUTE_SIGNATURE_CHARS),
            docblock=None, visibility=None, is_static=0, is_abstract=0, parent_class=None,
            file_hash=hashlib.sha256(code).hexdigest(), indexed_at=indexed_at))
        routes.raw_edges.append(RawEdge(fqn, f"file:{rel}", 'ROUTE', sig, rel, 1, 'js_direct'))


def collect_routes(target_path: str, php_files: List[str], indexed_at: str) -> RouteResult:
    """Laravel route symbols and their ROUTE raw edges for an indexed tree."""
    routes = RouteCollector(target_path, [f for f in php_files if f.endswith('.php')],
                            indexed_at).run()
    add_nuxt_routes(routes, target_path, php_files, indexed_at)
    return routes


def add_routes(parsed: 'ParseResult', target_path: str, php_files: List[str],
               indexed_at: str) -> int:
    """Appends the tree's routes to a full pass-1 result; returns how many there are."""
    routes = collect_routes(target_path, php_files, indexed_at)
    parsed.symbols.extend(routes.symbols)
    parsed.raw_edges.extend(routes.raw_edges)
    return len(routes.symbols)


def _http_match(route: List[str], url: List[str]) -> Optional[int]:
    """None when `url` is not `route`, else 1 when a catch-all took literal segments, 0 when
    it fits exactly. A dynamic URL segment fills only a parameter, a literal one only the same
    literal; `{x?}` may be missing at the end, `{x*}` takes the rest (Nuxt's `[...x]`)."""
    for i, seg in enumerate(route):
        param = seg.startswith('{')
        if param and seg.endswith('*}'):
            return int(any(u != HTTP_DYNAMIC_SEGMENT for u in url[i:]))
        if i >= len(url):
            return 0 if param and seg.endswith('?}') and i == len(route) - 1 else None
        if (url[i] == HTTP_DYNAMIC_SEGMENT) != param or (not param and url[i] != seg):
            return None
    return 0 if len(url) == len(route) else None


def resolve_edges(resolver: HierarchyResolver, raw_edges: List[RawEdge]) -> List[Edge]:
    """Pass 2 for `raw_edges`: register their hierarchy, then resolve every edge."""
    for raw in raw_edges:
        if raw.kind in ('extends', 'uses_trait', 'implements'):
            target = resolver.resolve_class_name(
                raw.scope_class or '', raw.current_ns or '', raw.file_aliases or {})
            resolver.add_relationship(raw.from_fqn, target, raw.edge_type)
        elif raw.kind == 'js_extends' and raw.edge_type == 'EXTENDS':
            target = resolver.js.class_target(raw)
            if target is not None:
                resolver.add_relationship(raw.from_fqn, target, 'EXTENDS')
    out: List[Edge] = []
    for raw in raw_edges:
        if raw.kind == 'js_emit':
            out.extend(resolver.js.emit_edges(raw))
            continue
        if raw.kind in ('http', 'js_ext_xtype'):
            hit = resolver.http_edge(raw) if raw.kind == 'http' else resolver.js.xtype_edge(raw)
            if hit is not None:
                out.append(hit)
            continue
        if raw.kind.startswith('js_'):
            out.append(resolver.js.resolve(raw))
            continue
        if raw.kind == 'dispatch':
            out.extend(resolver.dispatch_edges(raw))
            continue
        if raw.kind == 'form_event':
            out.extend(resolver.form_event_edges(raw))
            continue
        resolved = resolver.resolve_edge(raw)
        if resolved is not None:
            out.append(resolved)
    return out


def _insert_symbols(cur: sqlite3.Cursor, symbols: List[Symbol]) -> None:
    cur.executemany("""
    INSERT INTO symbols (
        fqn, type, file, line_start, line_end,
        signature, docblock, visibility, is_static,
        is_abstract, parent_class, file_hash, indexed_at, return_type
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
    """, (
        (
            s.fqn, s.type, s.file, s.line_start, s.line_end,
            s.signature, s.docblock, s.visibility, s.is_static,
            s.is_abstract, s.parent_class, s.file_hash, s.indexed_at, s.return_type
        )
        for s in symbols
    ))


def binding_rows(bindings: List[RawEdge]) -> List[Tuple[str, str, str, str, int]]:
    """`bindings` table rows (abstract, concrete, kind, file, line) of binding raw edges."""
    return [(b.scope_class or '', b.to_fqn or '', b.method_name or '', b.file, b.line)
            for b in bindings]


def _insert_bindings(cur: sqlite3.Cursor, rows: List[Tuple[str, str, str, str, int]]) -> None:
    cur.executemany(
        "INSERT INTO bindings (abstract, concrete, kind, file, line) VALUES (?, ?, ?, ?, ?);",
        rows)


def _insert_files(cur: sqlite3.Cursor, file_rows) -> None:
    cur.executemany(
        "INSERT OR REPLACE INTO files (file, file_hash, has_error, indexed_at, size, mtime_ns) "
        "VALUES (?, ?, ?, ?, ?, ?);",
        file_rows)


def _insert_edges(cur: sqlite3.Cursor, edges: List[Edge], known_fqns: Set[str]) -> Dict[str, int]:
    """
    Inserts edges and returns {'external': n, 'no_target': n}.

    An edge can be correctly resolved and still point outside the index --
    PHP built-ins (DateTime, stdClass, Countable), or vendor code skipped via
    --exclude. Counting those as plain "resolved" overstates the graph, and an
    agent that tries `code DateTime::format` gets a bare "not found".

    Computed from the symbol set the resolver already holds: a post-hoc
    `UPDATE ... WHERE NOT EXISTS` costs ~2.4s on 518k edges, a set membership
    test per edge costs nothing. It needs no maintained list of built-in
    classes and also catches whatever the exclude patterns left out.
    Three outcomes, not two. A resolved edge may point at an indexed symbol,
    at a real target outside the index, or -- for `include $var` -- at nothing
    computable at all. Folding the last two into "resolved" overstates how
    much of the graph can actually be navigated.
    """
    counter = {'external': 0, 'no_target': 0}

    def edge_rows():
        for e in edges:
            is_external = 0
            if e.to_fqn is None:
                if e.edge_type != 'DYNAMIC_UNRESOLVED':
                    counter['no_target'] += 1
            elif e.to_fqn not in known_fqns:
                is_external = 1
                counter['external'] += 1
            yield (e.from_fqn, e.to_fqn, e.edge_type, e.raw_expression,
                   e.file, e.line, is_external, e.callee_name)

    cur.executemany("""
    INSERT INTO edges (
        from_fqn, to_fqn, edge_type, raw_expression, file, line, is_external, callee_name
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
    """, edge_rows())
    return counter


def persist_index(db_path: str, all_symbols: List[Symbol], final_edges: List[Edge],
                  file_rows, known_fqns: Set[str],
                  meta: Dict[str, str],
                  bindings: List[Tuple[str, str, str, str, int]] = ()
                  ) -> Tuple[int, int]:
    """
    Writes a complete index and returns
    (external_edge_count, untargeted_edge_count).

    Shared by run_index and the self-test so both exercise the same persistence
    path -- when they were separate, the self-test silently missed the
    is_external column entirely. The insert helpers are also what the
    in-place incremental update uses, so there is still one copy of each
    INSERT.

    Atomic: the index is built in `<db>.tmp.<pid>` and moved over db_path only
    once it is complete and analyzed. Writing in place (DROP TABLE, then bulk
    insert with no journal on disk) let a concurrent `serve` or dashboard read
    empty tables as fact, and a crash mid-persist left a broken DB while the
    registry still showed the old metrics. Readers that opened the old file
    keep reading it until they reconnect.
    """
    tmp_path = f"{db_path}.tmp.{os.getpid()}"
    # Callers hold the project lock, so any other temp file is a leftover of a
    # run that was killed outright.
    for stale in glob.glob(glob.escape(db_path) + '.tmp.*'):
        _remove_db_files(stale)
    try:
        init_database(tmp_path, with_indexes=False)
        conn = sqlite3.connect(tmp_path)
        try:
            cur = conn.cursor()
            cur.execute("PRAGMA synchronous = OFF;")
            cur.execute("PRAGMA journal_mode = MEMORY;")

            cur.execute("BEGIN TRANSACTION;")
            full_meta = {
                'incremental_runs': '0', 'files_changed_since_full': '0',
                'config_fingerprint': config_fingerprint(meta.get('root_path', ''),
                                                         (r[0] for r in file_rows)),
                **meta, 'index_format': INDEX_FORMAT}
            for key, value in full_meta.items():
                cur.execute("INSERT INTO meta (key, value) VALUES (?, ?);", (key, value))
            _insert_symbols(cur, all_symbols)
            _insert_files(cur, file_rows)
            _insert_bindings(cur, list(bindings))
            counter = _insert_edges(cur, final_edges, known_fqns)
            create_indexes(cur)
            conn.commit()
            # ANALYZE lets the query planner pick sensibly between the
            # fqn/parent_class indexes.
            analyze(cur)
            conn.commit()
        finally:
            conn.close()
        # A journal left by an older in-place write would be "rolled back"
        # into the new file on its first open.
        for suffix in ('-journal', '-wal', '-shm'):
            if os.path.exists(db_path + suffix):
                os.remove(db_path + suffix)
        os.replace(tmp_path, db_path)
    except BaseException:
        _remove_db_files(tmp_path)
        raise
    return counter['external'], counter['no_target']


def _remove_db_files(path: str) -> None:
    for suffix in ('', '-journal', '-wal', '-shm'):
        try:
            os.remove(path + suffix)
        except FileNotFoundError:
            pass


def index_schema_is_current(db_path: str) -> bool:
    """True when the index has every column this version writes and queries."""
    try:
        conn, _ = get_connection(db_path)
    except Exception:
        return False
    try:
        edge_cols = {r[1] for r in conn.execute("PRAGMA table_info(edges);")}
        file_cols = {r[1] for r in conn.execute("PRAGMA table_info(files);")}
        has_bindings = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bindings';").fetchone()
        fmt = conn.execute("SELECT value FROM meta WHERE key = 'index_format';").fetchone()
    except sqlite3.Error:
        return False
    finally:
        conn.close()
    return (all(c in edge_cols for c in SCHEMA_EDGE_COLUMNS) and 'mtime_ns' in file_cols
            and has_bindings is not None and fmt is not None and fmt[0] == INDEX_FORMAT)


def index_totals(cur: sqlite3.Cursor) -> Dict[str, int]:
    """The registry summary, recomputed from the database itself."""
    files, err = cur.execute("SELECT COUNT(*), COALESCE(SUM(has_error), 0) FROM files;").fetchone()
    symbols = cur.execute("SELECT COUNT(*) FROM symbols;").fetchone()[0]
    edges, unresolved, external, untargeted = cur.execute("""
        SELECT COUNT(*),
               COALESCE(SUM(edge_type = 'DYNAMIC_UNRESOLVED'), 0),
               COALESCE(SUM(is_external), 0),
               COALESCE(SUM(to_fqn IS NULL AND edge_type != 'DYNAMIC_UNRESOLVED'), 0)
        FROM edges;""").fetchone()
    return {
        "files": files, "symbols": symbols, "edges": edges,
        "resolved_edges": edges - unresolved, "unresolved_edges": unresolved,
        "clean_parse_files": files - err, "error_parse_files": err,
        "external_edges": external, "untargeted_edges": untargeted,
    }


def language_totals(cur: sqlite3.Cursor, totals: Dict[str, int]) -> Dict[str, Dict[str, int]]:
    """
    Files and edge buckets per language ('php', 'js'), by the file an edge sits in;
    empty when the index has no JS/TS/Vue file, so PHP-only projects report as before.
    Only the JS files' edges are counted (through idx_edges_file); PHP is `totals` minus
    them -- a LIKE over every edge costs ~0.6 s on a large index.
    """
    js_files = [f for (f,) in cur.execute("SELECT file FROM files;")
                if f.lower().endswith(tuple(JS_DIALECTS))]
    if not js_files:
        return {}
    cur.execute("CREATE TEMP TABLE IF NOT EXISTS lang_js (file TEXT PRIMARY KEY);")
    cur.execute("DELETE FROM lang_js;")
    cur.executemany("INSERT INTO lang_js VALUES (?);", ((f,) for f in js_files))
    edges, unresolved, external, untargeted = cur.execute("""
        SELECT COUNT(*), COALESCE(SUM(edge_type = 'DYNAMIC_UNRESOLVED'), 0),
               COALESCE(SUM(is_external), 0),
               COALESCE(SUM(to_fqn IS NULL AND edge_type != 'DYNAMIC_UNRESOLVED'), 0)
        FROM edges WHERE file IN (SELECT file FROM lang_js);""").fetchone()
    cur.execute("DROP TABLE lang_js;")
    js = {"files": len(js_files), "edges": edges, "unresolved_edges": unresolved,
          "external_edges": external, "untargeted_edges": untargeted}
    php = {k: totals[k] - js[k] for k in js}
    return {"php": php, "js": js}


def format_language_totals(langs: Dict[str, Dict[str, int]], indent: str = '') -> List[str]:
    """One line per language: files, edges and the three resolved buckets."""
    lines = []
    for name, t in langs.items():
        e = t["edges"]
        pct = lambda n: f"{n / e * 100:.1f}%" if e else "N/A"
        internal = e - t["unresolved_edges"] - t["external_edges"] - t["untargeted_edges"]
        label = 'PHP' if name == 'php' else 'JS/TS/Vue'
        lines.append(f"{indent}{label + ':':<11}{t.get('files', 0):,} files, {e:,} edges -- "
                     f"in this codebase {pct(internal)}, external {pct(t['external_edges'])}, "
                     f"unresolved {pct(t['unresolved_edges'])}")
    return lines


@dataclass
class IncrementalResult:
    unchanged: int
    rehashed: int             # stat changed, content did not
    changed: List[str]
    removed: List[str]
    parse: Optional[ParseResult]
    timings: Dict[str, float]
    # Set when a changed file feeds resolution far beyond itself; nothing was
    # written and the caller must do a full index.
    full_reason: Optional[str] = None


# Config read while resolving but never indexed as source: tsconfig/jsconfig
# `paths` and Nuxt's auto-import setup. Their content is fingerprinted at full
# index time; any change sends --incremental to a full rebuild.
GLOBAL_CONFIG_NAMES = ('tsconfig.json', 'jsconfig.json',
                       'nuxt.config.ts', 'nuxt.config.js', 'nuxt.config.mjs')


def is_global_index_file(rel: str) -> Optional[str]:
    """
    Why a changed source file invalidates edges of untouched files, or None.
    Routes are matched by untouched JS calls and `route('name')`; auth
    config and service providers hold policies, bindings and listeners that
    edges everywhere were resolved through.
    """
    path = rel.replace(os.sep, '/')
    parts = path.split('/')
    if path.endswith('.php') and 'routes' in parts[:-1]:
        return "route file"
    if path == 'config/auth.php' or path.endswith('/config/auth.php'):
        return "auth config"
    if parts[-1].endswith('ServiceProvider.php'):
        return "service provider"
    if parts[-1] in GLOBAL_CONFIG_NAMES:
        return "framework config"
    return None


def config_fingerprint(target_path: str, rel_files: Iterable[str]) -> str:
    """
    sha256 of every GLOBAL_CONFIG_NAMES file in the root or an ancestor
    directory of an indexed JS/TS/Vue file -- the places js_package_root looks.
    Content, not mtime: touching a config file is not a change.
    """
    dirs = {''}
    for rel in rel_files:
        if js_dialect(rel) is None:
            continue
        d = posixpath.dirname(rel.replace(os.sep, '/'))
        while d and d not in dirs:
            dirs.add(d)
            d = posixpath.dirname(d)
    found = []
    for d in sorted(dirs):
        for name in GLOBAL_CONFIG_NAMES:
            rel = posixpath.join(d, name) if d else name
            try:
                with open(os.path.join(target_path, rel), 'rb') as fp:
                    found.append([rel, hashlib.sha256(fp.read()).hexdigest()])
            except OSError:
                continue
    return json.dumps(found)


def drift_line(runs: int, changes: int) -> Optional[str]:
    """The warning every --incremental leaves until the next full index."""
    if not runs:
        return None
    return (f"{runs} incremental update{'s' if runs != 1 else ''} since the last full index "
            f"({changes} file change{'s' if changes != 1 else ''}); edges in untouched files "
            f"may be stale -- run a full index to be sure")


def incremental_update(db_path: str, target_path: str, php_files: List[str],
                       indexed_at: str, jobs: Optional[int],
                       verbose: bool = True) -> IncrementalResult:
    """
    Brings an existing index up to date in place.

    A file whose (size, mtime) match the index is not read at all; one whose
    stat changed is hashed, and only a real content change re-parses it. Rows
    of changed and deleted files are replaced inside one transaction; nothing
    else is rewritten. Before this, `--incremental` loaded all 518k edges of a large index
    into Python, re-hashed all 20k files and rewrote the whole database even
    when nothing had changed (~5-9 s).

    Edges of untouched files are kept as they are, exactly as the previous
    reuse-based implementation did. What is refreshed is `is_external`: a
    symbol that appeared or disappeared flips every edge that targets it.
    """
    t0 = time.time()
    # Autocommit mode: transactions are opened explicitly below, and the
    # PRAGMA must run outside one.
    conn = sqlite3.connect(db_path, isolation_level=None)
    cur = conn.cursor()
    cur.execute("PRAGMA synchronous = OFF;")
    prev: Dict[str, Tuple[str, Optional[int], Optional[int]]] = {
        f: (h, size, mtime) for f, h, size, mtime in
        cur.execute("SELECT file, file_hash, size, mtime_ns FROM files;")
    }

    current: Dict[str, str] = {}
    unchanged = rehashed = 0
    changed: List[str] = []
    refresh: List[Tuple[int, int, str]] = []
    for fpath in php_files:
        rel = os.path.relpath(fpath, target_path)
        current[rel] = fpath
        old = prev.get(rel)
        try:
            st = os.stat(fpath)
        except OSError:
            continue
        if old is None:
            changed.append(fpath)
            continue
        if old[1] == st.st_size and old[2] == st.st_mtime_ns:
            unchanged += 1
            continue
        try:
            with open(fpath, 'rb') as fp:
                digest = hashlib.sha256(fp.read()).hexdigest()
        except OSError:
            changed.append(fpath)
            continue
        if digest == old[0]:
            rehashed += 1
            refresh.append((st.st_size, st.st_mtime_ns, rel))
        else:
            changed.append(fpath)
    removed = sorted(f for f in prev if f not in current)
    t_scan = time.time()

    for rel in sorted({os.path.relpath(f, target_path) for f in changed} | set(removed)):
        why = is_global_index_file(rel)
        if why:
            conn.close()
            return IncrementalResult(unchanged, rehashed, [], [], None,
                                     {'scan': t_scan - t0, 'total': time.time() - t0},
                                     full_reason=f"{rel} ({why}) changed")

    if not changed and not removed:
        if refresh:
            cur.execute("BEGIN TRANSACTION;")
            cur.executemany("UPDATE files SET size = ?, mtime_ns = ? WHERE file = ?;", refresh)
            cur.execute("COMMIT;")
        conn.close()
        return IncrementalResult(unchanged, rehashed, [], [], None,
                                 {'scan': t_scan - t0, 'total': time.time() - t0})

    parsed = parse_files(changed, target_path, indexed_at, jobs, verbose)
    t_parse = time.time()

    affected = sorted({os.path.relpath(f, target_path) for f in changed} | set(removed))
    cur.execute("CREATE TEMP TABLE affected (file TEXT PRIMARY KEY);")
    cur.executemany("INSERT INTO affected VALUES (?);", ((f,) for f in affected))

    # The resolver needs the whole symbol table, but only the three columns it reads.
    kept = [
        Symbol(None, fqn, typ, file, 0, 0, None, None, None, 0, 0, None, '', '', rtype)
        for fqn, typ, file, rtype in cur.execute(
            "SELECT fqn, type, file, return_type FROM symbols "
            "WHERE file NOT IN (SELECT file FROM affected) AND type != 'route' ORDER BY id;")
    ]
    old_fqns = {r[0] for r in cur.execute(
        "SELECT fqn FROM symbols WHERE file IN (SELECT file FROM affected) "
        "OR type = 'route';")}
    new_bindings = binding_rows(parsed.bindings)
    kept_bindings = cur.execute(
        "SELECT abstract, concrete, kind, file FROM bindings "
        "WHERE file NOT IN (SELECT file FROM affected) ORDER BY rowid;").fetchall()
    # Routes depend on other files (mounts, includes inside groups) and are few:
    # they are rebuilt whole on every update that changes anything. The resolver
    # sees them, so `route('name')` in a changed file finds its route.
    routes = collect_routes(target_path, php_files, indexed_at)
    resolver = HierarchyResolver(kept + parsed.symbols + routes.symbols,
                                 kept_bindings + [r[:4] for r in new_bindings])
    for f, t, et in cur.execute(
            "SELECT from_fqn, to_fqn, edge_type FROM edges "
            "WHERE edge_type IN ('EXTENDS', 'USES_TRAIT', 'IMPLEMENTS') AND to_fqn IS NOT NULL "
            "AND file NOT IN (SELECT file FROM affected) ORDER BY id;").fetchall():
        resolver.add_relationship(f, t, et)
    new_edges = resolve_edges(resolver, parsed.raw_edges)
    new_edges.extend(resolve_edges(resolver, routes.raw_edges))
    t_resolve = time.time()

    cur.execute("BEGIN TRANSACTION;")
    for table in ('symbols', 'edges', 'files', 'bindings'):
        cur.execute(f"DELETE FROM {table} WHERE file IN (SELECT file FROM affected);")
    cur.execute("DELETE FROM symbols WHERE type = 'route';")
    # Every edge out of a route (ROUTE, and INCLUDES for `Route::view`).
    cur.execute("DELETE FROM edges WHERE from_fqn >= 'route:' AND from_fqn < 'route;';")
    _insert_symbols(cur, parsed.symbols)
    _insert_symbols(cur, routes.symbols)
    _insert_bindings(cur, new_bindings)
    _insert_files(cur, parsed.file_rows)
    _insert_edges(cur, new_edges, resolver.symbol_fqns)
    new_fqns = {s.fqn for s in parsed.symbols} | {s.fqn for s in routes.symbols}
    appeared = [(f,) for f in sorted(new_fqns - old_fqns)]
    vanished = [(f,) for f in sorted(old_fqns - new_fqns) if f not in resolver.symbol_fqns]
    cur.executemany("UPDATE edges SET is_external = 0 WHERE to_fqn = ? AND is_external = 1;", appeared)
    cur.executemany("UPDATE edges SET is_external = 1 WHERE to_fqn = ? AND is_external = 0;", vanished)
    cur.executemany("UPDATE files SET size = ?, mtime_ns = ? WHERE file = ?;", refresh)
    cur.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('indexed_at', ?);", (indexed_at,))
    stored = dict(cur.execute("SELECT key, value FROM meta WHERE key IN "
                              "('incremental_runs', 'files_changed_since_full');").fetchall())
    for key, add in (('incremental_runs', 1), ('files_changed_since_full', len(affected))):
        cur.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?);",
                    (key, str(int(stored.get(key) or 0) + add)))
    cur.execute("COMMIT;")
    # Statistics only drift meaningfully when a sizeable share of files changed.
    if len(affected) > 0.05 * max(1, len(prev)):
        analyze(cur)
    conn.close()
    t_end = time.time()
    return IncrementalResult(unchanged, rehashed, sorted(affected), removed, parsed, {
        'scan': t_scan - t0, 'parse': t_parse - t_scan, 'resolve': t_resolve - t_parse,
        'persist': t_end - t_resolve, 'total': t_end - t0})


def run_index(project_name: str, target_path: str, jobs: Optional[int] = None,
              exclude: Optional[List[str]] = None, incremental: bool = False):
    """Two-pass scan and index into SQLite, updating the project registry."""
    name_error = validate_project_name(project_name)
    if name_error:
        raise CgmError(name_error)

    with project_index_lock(project_name):
        _run_index(project_name, target_path, jobs, exclude, incremental)


def _update_registry(project_name: str, target_path: str, db_path: str, indexed_at: str,
                     totals: Dict[str, int], exclude_patterns: List[str]) -> None:
    with registry_lock():
        registry = load_registry()
        registry[project_name] = {
            "root_path": target_path,
            "db_path": db_path,
            "indexed_at": indexed_at,
            **totals,
            "exclude_patterns": exclude_patterns,
        }
        save_registry(registry)


def _run_index(project_name: str, target_path: str, jobs: Optional[int],
               exclude: Optional[List[str]], incremental: bool):
    """Body of run_index; assumes the project lock is held."""
    target_path = os.path.abspath(target_path)
    if not os.path.exists(target_path):
        raise CgmError(f"Target path '{target_path}' does not exist.")

    ensure_cgm_dirs()
    db_path = os.path.join(CGM_DBS_DIR, f"{project_name}.sqlite")

    t0 = time.time()
    indexed_at = datetime.now(timezone.utc).isoformat()

    exclude_patterns = list(exclude or []) + load_cgmignore(target_path)
    if exclude_patterns:
        print(f"Exclude patterns: {', '.join(exclude_patterns)}")

    php_files = collect_php_files(target_path, exclude_patterns)
    total_files = len(php_files)
    js_count = sum(1 for f in php_files if not f.endswith('.php'))
    print(f"Found {total_files - js_count} PHP"
          f"{f' and {js_count} JS/TS/Vue' if js_count else ''} files to index in '{target_path}'.")

    if incremental:
        if not os.path.exists(db_path):
            print("Incremental requested but no existing index found; doing a full index.")
        elif not index_schema_is_current(db_path):
            print("Incremental requested but the index was built by an older cgm; "
                  "doing a full index once.")
        elif _stored_meta(db_path, 'root_path') not in (None, target_path) or \
                json.loads(_stored_meta(db_path, 'exclude_patterns') or '[]') != exclude_patterns:
            print("Incremental requested but the path or exclude patterns changed; doing a full index.")
        elif _stored_meta(db_path, 'config_fingerprint') != config_fingerprint(
                target_path, (os.path.relpath(f, target_path) for f in php_files)):
            print("Incremental requested but a tsconfig/jsconfig/nuxt.config changed (or the "
                  "index predates config tracking); doing a full index.")
        elif _run_incremental(project_name, target_path, db_path, php_files, indexed_at,
                              jobs, exclude_patterns, t0):
            return

    parsed = parse_files(php_files, target_path, indexed_at, jobs)
    route_count = add_routes(parsed, target_path, php_files, indexed_at)
    t_pass1 = time.time()

    # ---- Pass 2 --------------------------------------------------------------
    print("Pass 2: Resolving call graph and inheritance hierarchy...")
    bindings = binding_rows(parsed.bindings)
    resolver = HierarchyResolver(parsed.symbols, [r[:4] for r in bindings])
    final_edges = resolve_edges(resolver, parsed.raw_edges)
    t_pass2 = time.time()

    # ---- Persist -------------------------------------------------------------
    print(f"Persisting {len(parsed.symbols)} symbols and {len(final_edges)} edges to SQLite ({db_path})...")
    external_count, untargeted_count = persist_index(
        db_path, parsed.symbols, final_edges, parsed.file_rows, resolver.symbol_fqns,
        {'root_path': target_path, 'indexed_at': indexed_at,
         **({'exclude_patterns': json.dumps(exclude_patterns)} if exclude_patterns else {})},
        bindings
    )
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    languages = language_totals(cur, {
        "files": len(parsed.file_rows), "edges": len(final_edges),
        "unresolved_edges": sum(1 for e in final_edges if e.edge_type == 'DYNAMIC_UNRESOLVED'),
        "external_edges": external_count, "untargeted_edges": untargeted_count})

    # No VACUUM: persist_index builds a fresh file, so it has no free pages.
    conn.close()

    t1 = time.time()
    total_time = t1 - t0

    # ---- Statistics ----------------------------------------------------------
    resolved_count = sum(1 for e in final_edges if e.edge_type != 'DYNAMIC_UNRESOLVED')
    unresolved_count = len(final_edges) - resolved_count
    total_edges = len(final_edges)
    ratio_str = f"{resolved_count / total_edges * 100:.1f}%" if total_edges > 0 else "N/A"

    parsed_count = total_files - len(parsed.failed)
    clean_pct = f"{parsed.clean / total_files * 100:.1f}%" if total_files > 0 else "N/A"
    syntax_err_pct = f"{len(parsed.syntax_errors) / total_files * 100:.1f}%" if total_files > 0 else "N/A"

    _update_registry(project_name, target_path, db_path, indexed_at, {
        "files": total_files,
        "symbols": len(parsed.symbols),
        "edges": total_edges,
        "resolved_edges": resolved_count,
        "unresolved_edges": unresolved_count,
        "clean_parse_files": parsed.clean,
        "error_parse_files": len(parsed.syntax_errors),
        "external_edges": external_count,
        "untargeted_edges": untargeted_count,
        "incremental_runs": 0,
        "files_changed_since_full": 0,
        **({"languages": languages} if languages else {}),
    }, exclude_patterns)

    print("\n" + "=" * 50)
    print("INDEX SUMMARY")
    print("=" * 50)
    print(f"Target folder:            {target_path}")
    print(f"Files scanned:            {total_files}")
    print(f"Files parsed successfully:{parsed_count} (did not crash)")
    print(f"Files failed to parse:    {len(parsed.failed)}")
    print("\nParsing quality (tree-sitter syntax check):")
    print(f"  - Clean parse (has_error == False): {parsed.clean} ({clean_pct})")
    print(f"  - Syntax issues (has_error == True): {len(parsed.syntax_errors)} ({syntax_err_pct})")
    print("\nSymbol & Edge metrics:")
    print(f"Symbols extracted:        {len(parsed.symbols)}")
    if route_count:
        print(f"  - Routes:               {route_count}")
    print(f"Edges extracted (total):  {total_edges}")
    internal_count = resolved_count - external_count - untargeted_count
    internal_ratio = f"{internal_count / total_edges * 100:.1f}%" if total_edges > 0 else "N/A"
    print(f"  - Resolved edges:       {resolved_count} ({ratio_str})")
    print(f"      in this codebase:   {internal_count} ({internal_ratio})")
    print(f"      external:           {external_count} (target not in this index)")
    if untargeted_count:
        print(f"      no target:          {untargeted_count} (e.g. include $var)")
    print(f"  - DYNAMIC_UNRESOLVED:   {unresolved_count}")
    for line in format_language_totals(languages, '  By language, '):
        print(line)
    print("\nTiming:")
    print(f"  - Pass 1 (parse):       {t_pass1 - t0:.2f}s")
    print(f"  - Pass 2 (resolve):     {t_pass2 - t_pass1:.2f}s")
    print(f"  - Persist (SQLite):     {t1 - t_pass2:.2f}s")
    print(f"Total time:               {total_time:.2f}s")
    print("=" * 50)

    if parsed.syntax_errors:
        print("\nSample files with syntax issues (has_error == True, first 10):")
        for p in parsed.syntax_errors[:10]:
            print(f"  - {p}")

    if parsed.failed:
        print("\nFailed files sample:")
        for path, err in parsed.failed[:10]:
            print(f"  {path}: {err}")


def _stored_meta(db_path: str, key: str) -> Optional[str]:
    try:
        conn, _ = get_connection(db_path)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = ?;", (key,)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def _run_incremental(project_name: str, target_path: str, db_path: str,
                     php_files: List[str], indexed_at: str, jobs: Optional[int],
                     exclude_patterns: List[str], t0: float) -> bool:
    """False when the update needs a full index instead (nothing was written)."""
    res = incremental_update(db_path, target_path, php_files, indexed_at, jobs)
    if res.full_reason:
        print(f"Incremental update needs a full index: {res.full_reason}.")
        return False
    if res.parse is None:
        print(f"Index is up to date: {res.unchanged + res.rehashed} files unchanged"
              f"{f' ({res.rehashed} re-hashed, content identical)' if res.rehashed else ''}"
              f" -- {time.time() - t0:.2f}s.")
        return True

    conn = sqlite3.connect(db_path)
    totals = index_totals(conn.cursor())
    languages = language_totals(conn.cursor(), totals)
    if languages:
        totals["languages"] = languages
    drift = dict(conn.execute("SELECT key, value FROM meta WHERE key IN "
                              "('incremental_runs', 'files_changed_since_full');").fetchall())
    totals["incremental_runs"] = int(drift.get('incremental_runs') or 0)
    totals["files_changed_since_full"] = int(drift.get('files_changed_since_full') or 0)
    conn.close()
    _update_registry(project_name, target_path, db_path, indexed_at, totals, exclude_patterns)

    p = res.parse
    t = res.timings
    edges = totals['edges'] or 1
    internal = totals['resolved_edges'] - totals['external_edges'] - totals['untargeted_edges']
    print("\n" + "=" * 50)
    print("INCREMENTAL UPDATE")
    print("=" * 50)
    print(f"Files scanned:            {len(php_files)}")
    print(f"  - unchanged:            {res.unchanged + res.rehashed}")
    print(f"  - re-parsed:            {len(res.changed) - len(res.removed)}")
    print(f"  - removed:              {len(res.removed)}")
    if p.syntax_errors:
        print(f"  - syntax issues among re-parsed: {len(p.syntax_errors)}")
    if p.failed:
        print(f"  - failed to parse:      {len(p.failed)}")
    print(f"Symbols extracted:        {totals['symbols']}")
    print(f"Edges extracted (total):  {totals['edges']}")
    print(f"  - Resolved edges:       {totals['resolved_edges']} "
          f"({totals['resolved_edges'] / edges * 100:.1f}%)")
    print(f"      in this codebase:   {internal} ({internal / edges * 100:.1f}%)")
    print(f"      external:           {totals['external_edges']} (target not in this index)")
    print(f"  - DYNAMIC_UNRESOLVED:   {totals['unresolved_edges']}")
    for line in format_language_totals(languages, '  By language, '):
        print(line)
    print("\nTiming:")
    print(f"  - Scan (stat/hash):     {t['scan']:.2f}s")
    print(f"  - Pass 1 (parse):       {t['parse']:.2f}s")
    print(f"  - Pass 2 (resolve):     {t['resolve']:.2f}s")
    print(f"  - Persist (SQLite):     {t['persist']:.2f}s")
    print(f"Total time:               {time.time() - t0:.2f}s")
    print("=" * 50)
    print(drift_line(totals["incremental_runs"], totals["files_changed_since_full"]))
    return True


# ==============================================================================
# CLI Handlers
# ==============================================================================

def registry_buckets(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    The three resolved buckets of a registry entry (hard constraint 10): in this
    codebase, external, no target -- next to unresolved. The headline "resolved"
    ratio alone hides that part of it points outside the index. Entries written
    before the external count existed give None / "N/A".
    """
    edges = data.get("edges", 0)
    ext, unt = data.get("external_edges"), data.get("untargeted_edges")
    internal = (data.get("resolved_edges", 0) - ext - unt
                if ext is not None and unt is not None else None)
    pct = lambda n: f"{n / edges * 100:.1f}%" if edges and n is not None else "N/A"
    return {
        "internal_edges": internal, "internal_pct": pct(internal),
        "external_edges": ext, "external_pct": pct(ext),
        "untargeted_edges": unt,
        "unresolved_pct": pct(data.get("unresolved_edges", 0)),
        "languages": data.get("languages") or {},
        "language_lines": format_language_totals(data.get("languages") or {}),
    }


def run_list():
    """Prints every registered project as a compact table without scanning DB."""
    registry = load_registry()
    if not registry:
        print("No projects registered. Run 'cgm.py index <project_name> <root_path>' to register a project.")
        return

    headers = ["Project", "Files", "Symbols", "Edges", "Resolved %", "In codebase %", "Indexed At"]
    rows = []
    for name in sorted(registry.keys()):
        data = registry[name]
        files = data.get("files", 0)
        syms = data.get("symbols", 0)
        edges = data.get("edges", 0)
        res = data.get("resolved_edges", 0)
        ratio_str = f"{res / edges * 100:.1f}%" if edges > 0 else "N/A"
        indexed_at = data.get("indexed_at", "")
        db_path = data.get("db_path", "")
        if db_path and not os.path.exists(db_path):
            indexed_at += "  [db missing]"
        rows.append([
            name,
            f"{files:,}",
            f"{syms:,}",
            f"{edges:,}",
            ratio_str,
            registry_buckets(data)["internal_pct"],
            indexed_at
        ])

    col_widths = [len(h) for h in headers]
    for row in rows:
        for i, val in enumerate(row):
            col_widths[i] = max(col_widths[i], len(val))

    header_line = "  ".join(
        h.rjust(col_widths[i]) if i in (1, 2, 3, 4, 5) else h.ljust(col_widths[i])
        for i, h in enumerate(headers)
    )
    separator_line = "  ".join("-" * col_widths[i] for i in range(len(headers)))
    print(header_line)
    print(separator_line)
    for row in rows:
        row_line = "  ".join(
            val.rjust(col_widths[i]) if i in (1, 2, 3, 4, 5) else val.ljust(col_widths[i])
            for i, val in enumerate(row)
        )
        print(row_line)


def run_status(project_name: str):
    """Shows detailed index status for a single project without re-scanning DB."""
    registry = load_registry()
    if project_name not in registry:
        available = ", ".join(sorted(registry.keys())) if registry else "none"
        print(f"Error: Project '{project_name}' not found in registry (available: {available}).", file=sys.stderr)
        sys.exit(1)

    data = registry[project_name]
    files = data.get("files", 0)
    clean = data.get("clean_parse_files", 0)
    syntax_err = data.get("error_parse_files", 0)
    syms = data.get("symbols", 0)
    edges = data.get("edges", 0)
    res = data.get("resolved_edges", 0)
    unres = data.get("unresolved_edges", 0)

    clean_pct = f"{clean / files * 100:.1f}%" if files > 0 else "N/A"
    syntax_pct = f"{syntax_err / files * 100:.1f}%" if files > 0 else "N/A"
    res_pct = f"{res / edges * 100:.1f}%" if edges > 0 else "N/A"
    unres_pct = f"{unres / edges * 100:.1f}%" if edges > 0 else "N/A"

    db_path = data.get('db_path', '')
    db_missing = bool(db_path) and not os.path.exists(db_path)

    print(f"Project:            {project_name}")
    print(f"Root path:          {data.get('root_path', '')}")
    print(f"Database:           {db_path}"
          f"{'   [MISSING - metrics below are stale; re-index]' if db_missing else ''}")
    print(f"Last indexed:       {data.get('indexed_at', '')}")
    drift = drift_line(data.get("incremental_runs", 0), data.get("files_changed_since_full", 0))
    if drift:
        print(f"Drift:              {drift}")
    print()
    print(f"Files scanned:      {files:,}")
    print(f"  - Clean parse:    {clean:,} ({clean_pct})")
    print(f"  - Syntax issues:  {syntax_err:,} ({syntax_pct})")
    print()
    print(f"Symbols extracted:  {syms:,}")
    ext = data.get("external_edges")
    print(f"Edges (total):      {edges:,}")
    print(f"  - Resolved:       {res:,} ({res_pct})")
    if ext is not None:
        # Three buckets, not two. "Resolved" counts targets that are real but
        # live outside the index (PHP built-ins, excluded code), so quoting the
        # headline ratio without this split overstates how much of the graph is
        # actually navigable.
        untargeted = data.get("untargeted_edges", 0)
        internal = res - ext - untargeted
        int_pct = f"{internal / edges * 100:.1f}%" if edges > 0 else "N/A"
        ext_pct = f"{ext / edges * 100:.1f}%" if edges > 0 else "N/A"
        print(f"    - in this codebase: {internal:,} ({int_pct})")
        print(f"    - external:         {ext:,} ({ext_pct}) - target not in this index")
        if untargeted:
            print(f"    - no target:        {untargeted:,} (e.g. include $var)")
    print(f"  - Unresolved:     {unres:,} ({unres_pct})")
    languages = data.get("languages")
    if languages:
        print()
        print("By language (edges counted in the file they sit in):")
        for line in format_language_totals(languages, '  '):
            print(line)


def run_remove(project_name: str, keep_db: bool = False):
    """Unregisters a project and, unless asked otherwise, deletes its database."""
    name_error = validate_project_name(project_name)
    if name_error:
        raise CgmError(name_error)
    # Refuses (CgmLockedError) while the project is being indexed, which would
    # otherwise re-register it a moment later.
    with project_index_lock(project_name):
        try:
            with registry_lock():
                registry = load_registry()
                if project_name not in registry:
                    available = ", ".join(sorted(registry.keys())) if registry else "none"
                    raise CgmError(f"Project '{project_name}' not found in registry "
                                   f"(available: {available}).")
                db_path = registry[project_name].get("db_path", "")
                del registry[project_name]
                save_registry(registry)
        finally:
            # The lock file is only meaningful while a project exists; removing
            # it here (we hold it) keeps ~/.cgm from collecting one per name.
            try:
                os.remove(os.path.join(CGM_DIR, f"{project_name}.lock"))
            except OSError:
                pass
    print(f"Unregistered project '{project_name}'.")

    if keep_db:
        print(f"Kept database at {db_path}")
        return

    # Only ever delete inside the store, whatever the registry claims.
    store = os.path.realpath(CGM_DBS_DIR)
    if db_path and os.path.commonpath([store, os.path.realpath(db_path)]) != store:
        print(f"Refusing to delete '{db_path}': outside {store}. "
              f"Remove it yourself if you meant to.", file=sys.stderr)
        return
    if db_path and os.path.exists(db_path):
        try:
            os.remove(db_path)
            print(f"Deleted database {db_path}")
        except OSError as e:
            print(f"Warning: could not delete '{db_path}': {e}", file=sys.stderr)


def run_find(query: str, project_name: Optional[str] = None,
             limit: Optional[int] = None, offset: int = 0,
             types: Optional[List[str]] = None):
    """Finds symbols by exact or partial name. Partial class name lists its members."""
    _, db_path = resolve_project_db(project_name)
    out = query_find(db_path, query, limit, offset, types)
    if out:
        print(out)


def run_file(path: str, project_name: Optional[str] = None,
             limit: Optional[int] = None, offset: int = 0):
    """Lists every symbol declared in one file."""
    _, db_path = resolve_project_db(project_name)
    out = query_file(db_path, path, limit, offset)
    if out:
        print(out)


def run_impl(fqn: str, project_name: Optional[str] = None,
             limit: Optional[int] = None, offset: int = 0):
    """Lists types that extend, implement or use the given type."""
    _, db_path = resolve_project_db(project_name)
    out = query_impl(db_path, fqn, limit, offset)
    if out:
        print(out)


def run_uses(fqn: str, project_name: Optional[str] = None,
             limit: Optional[int] = None, offset: int = 0):
    """Lists types the given type extends, implements or uses."""
    _, db_path = resolve_project_db(project_name)
    out = query_uses(db_path, fqn, limit, offset)
    if out:
        print(out)


def run_code(fqn: str, project_name: Optional[str] = None,
             file: Optional[str] = None, line: Optional[int] = None):
    """Prints the exact source code lines for a given symbol."""
    _, db_path = resolve_project_db(project_name)
    try:
        code_str = query_code(db_path, fqn, file, line)
        sys.stdout.write(code_str)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


def run_callers(fqn: str, project_name: Optional[str] = None,
                limit: Optional[int] = None, offset: int = 0):
    """Outputs all callers of a symbol."""
    _, db_path = resolve_project_db(project_name)
    out = query_callers(db_path, fqn, limit, offset)
    if out:
        print(out)


def run_trace(fqn: str, project_name: Optional[str] = None, direction: str = 'up',
              depth: int = 3, limit: Optional[int] = None, to: Optional[str] = None):
    """Bounded transitive callers (up) or callees (down), or one path with --to."""
    _, db_path = resolve_project_db(project_name)
    try:
        out = query_trace(db_path, fqn, direction, depth, limit, to)
    except ValueError as e:
        raise CgmError(str(e))
    if out:
        print(out)


def run_callees(fqn: str, project_name: Optional[str] = None,
                limit: Optional[int] = None, offset: int = 0):
    """Outputs all callees called by a symbol."""
    _, db_path = resolve_project_db(project_name)
    out = query_callees(db_path, fqn, limit, offset)
    if out:
        print(out)


# ==============================================================================
# MCP Server Implementation
# ==============================================================================

def create_mcp_server(db_path: str, server_name: str = "cgm"):
    """Instantiates FastMCP server scoped to the provided database."""
    FastMCP = _load_fastmcp()
    if FastMCP is None:
        print("Error: MCP package is not installed. Install with 'pip install mcp'.", file=sys.stderr)
        sys.exit(1)

    server = FastMCP("cgm")
    for name, description, fn in mcp_tool_functions(db_path):
        server.tool(name=name, description=description)(fn)
    return server


def mcp_tool_functions(db_path: str) -> List[Tuple[str, str, Any]]:
    """
    The MCP tools as plain (name, description, function) triples, so the
    self-test can call them without the `mcp` package.
    """
    tools: List[Tuple[str, str, Any]] = []

    def tool(name: str, description: str):
        def register(fn):
            tools.append((name, description, fn))
            return fn
        return register

    # Hard ceiling on what a tool call may return. The CLI treats --limit 0 as
    # "no cap", which is fine at a terminal redirecting to a file, but an agent
    # passing 0 (or something enormous) would pull the very payload the caps
    # exist to prevent.
    MCP_MAX_LIMIT = 500

    def _bound(limit: int, default: int) -> int:
        if limit is None or limit <= 0:
            return default
        return min(limit, MCP_MAX_LIMIT)

    # Bounded LRU cache. The previous unbounded dict grew without limit for the
    # lifetime of the stdio server, retaining every result ever produced.
    # Keyed on the DB file's identity too: a re-index (a new file, see
    # persist_index) or an in-place incremental write changes it, so a
    # long-lived `serve` never answers from a graph that no longer exists.
    query_cache: "OrderedDict[Tuple[Any, ...], str]" = OrderedDict()
    CACHE_MAX = 256

    def db_stamp() -> Optional[Tuple[int, int, int]]:
        try:
            st = os.stat(db_path)
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def cached(kind: str, key: str, limit: Optional[int], offset: int, produce) -> str:
        cache_key = (db_stamp(), kind, key, limit if limit is not None else -1, offset)
        if cache_key in query_cache:
            query_cache.move_to_end(cache_key)
            return query_cache[cache_key]
        result = produce()
        query_cache[cache_key] = result
        if len(query_cache) > CACHE_MAX:
            query_cache.popitem(last=False)
        return result

    @tool(
        name="cgm_find",
        description=(
            "Search PHP and JS/TS/Vue symbols by exact name or substring; a class name also "
            "lists its members with signatures and line ranges. Use it instead of grep to locate "
            "definitions. FQN forms: PHP `Class::method`, `Ns\\func`, `file:path`; JS/TS/Vue "
            "`<path>:name`, `<path>:Class::method`; routes `route:GET /path` (Nuxt pages "
            "`route:PAGE /path`; a route's callees are its handler); externals `npm:pkg:name`. "
            "Capped: on a 'showing N of M' note, narrow the query or page with offset. "
            "'type' (comma-separated: class, interface, trait, enum, method, function, "
            "property, constant, enum_case, file, route) restricts the kinds."
        ),
    )
    def cgm_find(query: str, limit: int = DEFAULT_FIND_LIMIT, offset: int = 0,
                 type: str = "") -> str:
        limit = _bound(limit, DEFAULT_FIND_LIMIT)
        types = [t.strip() for t in type.split(',') if t.strip() in SYMBOL_TYPES] or None
        return cached("cgm_find", f"{query}\x00{type}", limit, offset,
                      lambda: query_find(db_path, query, limit, offset, types))

    @tool(
        name="cgm_code",
        description=(
            "Return the exact source of one symbol by FQN (forms as in cgm_find), instead of "
            "reading the whole file. "
            "If the symbol is declared in several files, or the file changed since indexing, the output "
            "is prefixed with a '// [cgm warning]' line naming the alternatives. To read one of those "
            "alternatives instead, call again with 'file' set to the path it names. Two "
            "declarations in one file (guarded branches) are told apart by 'line', the "
            "declaration's first line."
        )
    )
    def cgm_code(fqn: str, file: str = "", line: int = 0) -> str:
        # Never cached: the staleness check reads the file on every call, and
        # that check is the point of the tool after an agent edits code.
        try:
            return query_code(db_path, fqn, file or None, line or None)
        except Exception as e:
            return f"Error: {e}"

    @tool(
        name="cgm_callers",
        description=(
            "Find every call site of a symbol by FQN (forms as in cgm_find), including JS calls "
            "reaching a route. Returns caller FQN, file, line and edge type. "
            "Use this to assess the blast radius and impact of modifying a method before making changes. "
            "Results are capped; when truncated, a ranked 'top callers by volume' summary is appended so a "
            "hot symbol stays answerable without listing every row."
        )
    )
    def cgm_callers(fqn: str, limit: int = DEFAULT_EDGE_LIMIT, offset: int = 0) -> str:
        limit = _bound(limit, DEFAULT_EDGE_LIMIT)
        return cached("cgm_callers", fqn, limit, offset,
                      lambda: query_callers(db_path, fqn, limit, offset))

    @tool(
        name="cgm_callees",
        description=(
            "List everything a symbol (FQN, forms as in cgm_find) calls: resolved targets and "
            "unresolved expressions. A target marked '(external)' resolved correctly but is not in "
            "this index (a built-in, npm package or excluded code), so do not call cgm_code on it. "
            "Use this instead of reading the full source file when you need to understand what a method "
            "depends on before changing it. Results are capped; page with the offset argument."
        )
    )
    def cgm_callees(fqn: str, limit: int = DEFAULT_EDGE_LIMIT, offset: int = 0) -> str:
        limit = _bound(limit, DEFAULT_EDGE_LIMIT)
        return cached("cgm_callees", fqn, limit, offset,
                      lambda: query_callees(db_path, fqn, limit, offset))

    @tool(
        name="cgm_file",
        description=(
            "List every symbol declared in one PHP or JS/TS/Vue file - classes, methods, properties, "
            "constants - in declaration order, with signatures and line ranges. Accepts a "
            "relative path or a fragment such as a bare filename. Use this instead of reading "
            "a long file when you only need to know what it contains and where."
        )
    )
    def cgm_file(path: str, limit: int = DEFAULT_FIND_LIMIT, offset: int = 0) -> str:
        limit = _bound(limit, DEFAULT_FIND_LIMIT)
        return cached("cgm_file", path, limit, offset,
                      lambda: query_file(db_path, path, limit, offset))

    @tool(
        name="cgm_trace",
        description=(
            "Walk callers ('up', default) or callees ('down') transitively, up to 'depth' hops "
            "(default 3, max 8), through calls, routes and includes. 'up' lists the entry points "
            "(routes, files, uncalled symbols) with their shortest chain to the symbol, then every "
            "symbol reached. Pass 'to' to get one shortest path to that symbol instead. Use it "
            "instead of chaining cgm_callers by hand."
        )
    )
    def cgm_trace(fqn: str, direction: str = "up", depth: int = 3, to: str = "",
                  limit: int = DEFAULT_EDGE_LIMIT) -> str:
        limit = _bound(limit, DEFAULT_EDGE_LIMIT)

        def produce() -> str:
            try:
                return query_trace(db_path, fqn, direction, depth, limit, to or None)
            except Exception as e:
                return f"Error: {e}"
        return cached("cgm_trace", f"{fqn}\x00{direction}\x00{depth}\x00{to}", limit, 0, produce)

    @tool(
        name="cgm_status",
        description=(
            "When the index was built, how much of it resolves (in this codebase / external / "
            "unresolved, per language) and how many indexed files were edited since. Call it "
            "once before relying on the graph, and after editing code."
        )
    )
    def cgm_status() -> str:
        try:
            return format_status(get_index_status(db_path))
        except Exception as e:
            return f"Error: {e}"

    @tool(
        name="cgm_impl",
        description=(
            "Given a class, interface or trait, list every type that extends it, implements it, "
            "or uses it as a trait. Use this to find implementations behind an interface, or to "
            "judge the blast radius of changing a base class."
        )
    )
    def cgm_impl(fqn: str, limit: int = DEFAULT_EDGE_LIMIT, offset: int = 0) -> str:
        limit = _bound(limit, DEFAULT_EDGE_LIMIT)
        return cached("cgm_impl", fqn, limit, offset,
                      lambda: query_impl(db_path, fqn, limit, offset))

    @tool(
        name="cgm_uses",
        description=(
            "Given a class, list the types it extends, implements or uses as traits - its "
            "supertypes. Use this to walk up an inheritance chain without opening files. "
            "A target marked '(external)' is not in this index (a PHP built-in, or code "
            "excluded at index time), so cgm_code will not find it."
        )
    )
    def cgm_uses(fqn: str, limit: int = DEFAULT_EDGE_LIMIT, offset: int = 0) -> str:
        limit = _bound(limit, DEFAULT_EDGE_LIMIT)
        return cached("cgm_uses", fqn, limit, offset,
                      lambda: query_uses(db_path, fqn, limit, offset))

    return tools


def run_serve(project_name: Optional[str] = None):
    """Starts the stdio MCP server for the resolved project."""
    pname, db_path = resolve_project_db(project_name)
    server = create_mcp_server(db_path, pname)
    server.run(transport="stdio")


# ==============================================================================
# Web Dashboard Implementation
# ==============================================================================

HTML_DASHBOARD = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>PHP Code-Graph Memory — Dashboard</title>
  <style>
    :root {
      --bg: #0b0f19;
      --card-bg: #151d30;
      --card-hover: #1b263f;
      --card-subtle: #0f172a;
      --border: #263352;
      --border-light: #33446b;
      --text: #f8fafc;
      --text-dim: #94a3b8;
      --text-muted: #64748b;
      --primary: #3b82f6;
      --primary-hover: #2563eb;
      --primary-glow: rgba(59, 130, 246, 0.2);
      --success: #10b981;
      --success-bg: rgba(16, 185, 129, 0.12);
      --warning: #f59e0b;
      --warning-bg: rgba(245, 158, 11, 0.12);
      --danger: #ef4444;
      --danger-bg: rgba(239, 68, 68, 0.12);
      --badge-bg: #1e293b;
      --code-bg: #070a12;
      --font-sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }

    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: var(--font-sans);
      background-color: var(--bg);
      color: var(--text);
      line-height: 1.5;
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }

    /* Header */
    header {
      background-color: var(--card-bg);
      border-bottom: 1px solid var(--border);
      padding: 14px 28px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      position: sticky;
      top: 0;
      z-index: 50;
    }
    .header-brand {
      display: flex;
      align-items: center;
      gap: 12px;
      text-decoration: none;
      color: inherit;
      cursor: pointer;
    }
    .brand-icon {
      width: 32px;
      height: 32px;
      background: linear-gradient(135deg, #3b82f6, #8b5cf6);
      border-radius: 8px;
      display: flex;
      align-items: center;
      justify-content: center;
      font-weight: 800;
      font-size: 14px;
      color: #fff;
    }
    .brand-title {
      font-size: 17px;
      font-weight: 700;
      letter-spacing: -0.3px;
    }
    .brand-subtitle {
      font-size: 12px;
      color: var(--text-muted);
      font-weight: 400;
    }
    .header-badge {
      display: flex;
      align-items: center;
      gap: 8px;
      background: var(--card-subtle);
      border: 1px solid var(--border);
      border-radius: 9999px;
      padding: 4px 12px;
      font-size: 12px;
      color: var(--text-dim);
    }
    .status-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background-color: var(--success);
      box-shadow: 0 0 8px var(--success);
    }

    /* Container */
    main {
      flex: 1;
      max-width: 1320px;
      width: 100%;
      margin: 0 auto;
      padding: 24px;
    }

    /* Cards */
    .card {
      background-color: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 22px;
      margin-bottom: 24px;
      box-shadow: 0 4px 14px rgba(0, 0, 0, 0.25);
    }
    .card-title {
      font-size: 16px;
      font-weight: 600;
      margin-bottom: 6px;
      display: flex;
      align-items: center;
      justify-content: space-between;
    }
    .card-subtitle {
      font-size: 13px;
      color: var(--text-dim);
      margin-bottom: 16px;
    }

    /* Tables */
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 14px;
      text-align: left;
    }
    th {
      background-color: var(--card-subtle);
      color: var(--text-dim);
      font-weight: 600;
      padding: 10px 14px;
      border-bottom: 1px solid var(--border);
      text-transform: uppercase;
      font-size: 11px;
      letter-spacing: 0.5px;
    }
    td {
      padding: 12px 14px;
      border-bottom: 1px solid var(--border);
      vertical-align: middle;
    }
    tr:last-child td {
      border-bottom: none;
    }
    tbody tr:hover {
      background-color: var(--card-hover);
    }

    /* Buttons & Inputs */
    .btn {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 8px 16px;
      border-radius: 6px;
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
      border: 1px solid transparent;
      transition: all 0.15s ease;
      text-decoration: none;
    }
    .btn-primary {
      background-color: var(--primary);
      color: #fff;
    }
    .btn-primary:hover {
      background-color: var(--primary-hover);
      box-shadow: 0 0 12px var(--primary-glow);
    }
    .btn-secondary {
      background-color: var(--card-subtle);
      border-color: var(--border);
      color: var(--text-dim);
    }
    .btn-secondary:hover {
      background-color: var(--card-hover);
      color: var(--text);
      border-color: var(--border-light);
    }
    .btn-sm {
      padding: 4px 10px;
      font-size: 12px;
    }
    .btn:disabled {
      opacity: 0.5;
      cursor: not-allowed;
    }

    .form-group {
      margin-bottom: 14px;
    }
    .form-label {
      display: block;
      font-size: 13px;
      font-weight: 500;
      margin-bottom: 6px;
      color: var(--text);
    }
    .form-input {
      width: 100%;
      padding: 8px 12px;
      background-color: var(--card-subtle);
      border: 1px solid var(--border);
      border-radius: 6px;
      color: var(--text);
      font-size: 13px;
      font-family: inherit;
      outline: none;
      transition: border-color 0.15s;
    }
    .form-input:focus {
      border-color: var(--primary);
      box-shadow: 0 0 0 2px var(--primary-glow);
    }
    .form-row {
      display: grid;
      grid-template-columns: 240px 1fr auto;
      gap: 12px;
      align-items: flex-end;
    }

    /* Badges */
    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.3px;
    }
    .badge-success { background: var(--success-bg); color: var(--success); }
    .badge-warning { background: var(--warning-bg); color: var(--warning); }
    .badge-danger { background: var(--danger-bg); color: var(--danger); }
    .badge-neutral { background: var(--badge-bg); color: var(--text-dim); }
    .badge-primary { background: rgba(59, 130, 246, 0.15); color: #60a5fa; }
    .badge-purple { background: rgba(168, 85, 247, 0.15); color: #c084fc; }

    /* Stats Grid */
    .stats-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }
    .stat-card {
      background-color: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 16px;
    }
    .stat-label {
      font-size: 12px;
      color: var(--text-muted);
      text-transform: uppercase;
      letter-spacing: 0.5px;
      margin-bottom: 4px;
    }
    .stat-value {
      font-size: 26px;
      font-weight: 700;
      color: var(--text);
      margin-bottom: 4px;
    }
    .stat-sub {
      font-size: 12px;
      color: var(--text-dim);
    }

    /* Explorer Split Layout */
    .explorer-container {
      display: grid;
      grid-template-columns: 380px 1fr;
      gap: 20px;
      align-items: start;
    }
    @media (max-width: 980px) {
      .explorer-container { grid-template-columns: 1fr; }
      .form-row { grid-template-columns: 1fr; }
    }

    .symbols-list {
      background-color: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      max-height: 640px;
      overflow-y: auto;
    }
    .symbols-list-header {
      padding: 12px 14px;
      background-color: var(--card-subtle);
      border-bottom: 1px solid var(--border);
      font-size: 12px;
      font-weight: 600;
      color: var(--text-dim);
      text-transform: uppercase;
      letter-spacing: 0.5px;
    }
    .symbol-item {
      padding: 12px 14px;
      border-bottom: 1px solid var(--border);
      cursor: pointer;
      transition: background-color 0.15s;
    }
    .symbol-item:hover {
      background-color: var(--card-hover);
    }
    .symbol-item.active {
      background-color: rgba(59, 130, 246, 0.15);
      border-left: 3px solid var(--primary);
    }
    .symbol-item:last-child {
      border-bottom: none;
    }
    .sym-fqn {
      font-family: var(--font-mono);
      font-size: 13px;
      font-weight: 600;
      color: #93c5fd;
      word-break: break-all;
    }
    .sym-sig {
      font-size: 11px;
      color: var(--text-dim);
      margin-top: 2px;
      font-family: var(--font-mono);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .sym-loc {
      font-size: 11px;
      color: var(--text-muted);
      margin-top: 4px;
    }

    /* Inspector */
    .inspector {
      background-color: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      overflow: hidden;
    }
    .inspector-header {
      padding: 16px 20px;
      background-color: var(--card-subtle);
      border-bottom: 1px solid var(--border);
    }
    .inspector-title {
      font-family: var(--font-mono);
      font-size: 16px;
      font-weight: 700;
      color: #60a5fa;
      word-break: break-all;
    }
    .inspector-sig {
      font-family: var(--font-mono);
      font-size: 12px;
      color: #38bdf8;
      margin-top: 4px;
    }
    .inspector-meta {
      font-size: 12px;
      color: var(--text-dim);
      margin-top: 6px;
      display: flex;
      gap: 16px;
      flex-wrap: wrap;
    }
    .tabs-nav {
      display: flex;
      border-bottom: 1px solid var(--border);
      background-color: var(--card-subtle);
    }
    .tab-btn {
      padding: 10px 18px;
      background: none;
      border: none;
      color: var(--text-dim);
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
      border-bottom: 2px solid transparent;
      transition: all 0.15s;
      display: flex;
      align-items: center;
      gap: 6px;
    }
    .tab-btn:hover {
      color: var(--text);
    }
    .tab-btn.active {
      color: var(--primary);
      border-bottom-color: var(--primary);
      background-color: var(--card-bg);
    }
    .tab-pane {
      display: none;
      padding: 16px;
      min-height: 280px;
    }
    .tab-pane.active {
      display: block;
    }

    /* Code Block */
    .code-container {
      position: relative;
      background-color: var(--code-bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      overflow: hidden;
    }
    .code-toolbar {
      display: flex;
      justify-content: flex-end;
      padding: 6px 12px;
      background: rgba(255, 255, 255, 0.03);
      border-bottom: 1px solid var(--border);
    }
    pre.code-view {
      padding: 16px;
      font-family: var(--font-mono);
      font-size: 13px;
      line-height: 1.55;
      color: #e2e8f0;
      overflow-x: auto;
      white-space: pre;
    }

    /* Search Bar */
    .search-box-row {
      display: flex;
      gap: 10px;
      margin-bottom: 12px;
    }

    /* Modal Backdrop & Spinner */
    .modal-backdrop {
      display: none;
      position: fixed;
      top: 0; left: 0; right: 0; bottom: 0;
      background: rgba(5, 8, 15, 0.85);
      backdrop-filter: blur(4px);
      z-index: 100;
      align-items: center;
      justify-content: center;
    }
    .modal-backdrop.active {
      display: flex;
    }
    .modal-box {
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 32px;
      max-width: 480px;
      width: 90%;
      text-align: center;
      box-shadow: 0 12px 36px rgba(0, 0, 0, 0.6);
    }
    .modal-title {
      font-size: 18px;
      font-weight: 700;
      margin-bottom: 8px;
    }
    .modal-desc {
      font-size: 13px;
      color: var(--text-dim);
      margin-bottom: 16px;
      line-height: 1.5;
    }
    .modal-timer {
      font-family: var(--font-mono);
      font-size: 14px;
      color: var(--primary);
      font-weight: 600;
    }
    .spinner {
      width: 46px;
      height: 46px;
      border: 3px solid var(--border);
      border-top-color: var(--primary);
      border-radius: 50%;
      animation: spin 0.8s linear infinite;
      margin: 0 auto 18px;
    }
    @keyframes spin { to { transform: rotate(360deg); } }

    /* Toast */
    .toast {
      position: fixed;
      bottom: 24px;
      right: 24px;
      padding: 10px 18px;
      border-radius: 6px;
      font-size: 13px;
      background: var(--card-bg);
      color: var(--text);
      border: 1px solid var(--border);
      box-shadow: 0 6px 16px rgba(0,0,0,0.3);
      opacity: 0;
      transform: translateY(10px);
      transition: all 0.2s ease;
      pointer-events: none;
      z-index: 1000;
    }
    .toast.show {
      opacity: 1;
      transform: translateY(0);
    }

    /* Utilities */
    .mono { font-family: var(--font-mono); }
    .text-right { text-align: right; }
    .empty-placeholder {
      padding: 44px 20px;
      text-align: center;
      color: var(--text-muted);
      font-size: 14px;
    }
    .hidden { display: none !important; }
    .alert {
      padding: 10px 14px;
      border-radius: 6px;
      font-size: 13px;
      margin-bottom: 14px;
    }
    .alert-error {
      background-color: var(--danger-bg);
      color: #fca5a5;
      border: 1px solid rgba(239, 68, 68, 0.3);
    }
    .alert-success {
      background-color: var(--success-bg);
      color: #86efac;
      border: 1px solid rgba(16, 185, 129, 0.3);
    }
    a.table-link {
      color: #60a5fa;
      text-decoration: none;
      font-weight: 600;
    }
    a.table-link:hover {
      text-decoration: underline;
    }
    a.sym-link {
      color: #93c5fd;
      text-decoration: none;
      cursor: pointer;
    }
    a.sym-link:hover {
      text-decoration: underline;
    }
    .back-btn {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      color: var(--text-dim);
      font-size: 13px;
      cursor: pointer;
      margin-bottom: 16px;
      text-decoration: none;
    }
    .back-btn:hover {
      color: var(--text);
    }
  </style>
</head>
<body>

  <!-- Header -->
  <header>
    <div class="header-brand" onclick="navigateTo('/')">
      <div class="brand-icon">CGM</div>
      <div>
        <div class="brand-title">PHP Code-Graph Memory</div>
        <div class="brand-subtitle">Local Intelligence Dashboard</div>
      </div>
    </div>
    <div class="header-badge">
      <span class="status-dot"></span>
      <span class="mono">127.0.0.1 (Localhost only)</span>
    </div>
  </header>

  <!-- Main Content Container -->
  <main>

    <!-- VIEW 1: DASHBOARD (PROJECTS OVERVIEW) -->
    <div id="view-dashboard">
      <div class="card">
        <div class="card-title">
          <span>Registered Projects</span>
          <span class="badge badge-neutral" id="project-count-badge">0 projects</span>
        </div>
        <div class="card-subtitle">
          Projects stored in <span class="mono">~/.cgm/registry.json</span> and backed by local SQLite graphs.
        </div>

        <div id="projects-table-container">
          <table>
            <thead>
              <tr>
                <th>Project</th>
                <th class="text-right">Files</th>
                <th class="text-right">Symbols</th>
                <th class="text-right">Edges</th>
                <th class="text-right">Resolved %</th>
                <th class="text-right">In codebase %</th>
                <th>Last Indexed</th>
                <th class="text-right">Action</th>
              </tr>
            </thead>
            <tbody id="projects-table-body">
              <tr>
                <td colspan="7" class="empty-placeholder">Loading registered projects...</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Add Project Form Card -->
      <div class="card">
        <div class="card-title">Add &amp; Index Project</div>
        <div class="card-subtitle">
          Register and index a new PHP codebase folder. Scanning, AST parsing, and graph resolution will run synchronously.
        </div>

        <div id="add-alert" class="alert alert-error hidden"></div>

        <form id="form-add-project" onsubmit="handleAddProject(event)">
          <div class="form-row">
            <div class="form-group">
              <label class="form-label" for="input-proj-name">Project Name</label>
              <input type="text" id="input-proj-name" class="form-input" placeholder="e.g. myapp" required />
            </div>
            <div class="form-group">
              <label class="form-label" for="input-proj-path">Absolute Root Path</label>
              <input type="text" id="input-proj-path" class="form-input mono" placeholder="e.g. /path/to/project" required />
            </div>
            <div class="form-group">
              <button type="submit" id="btn-submit-add" class="btn btn-primary">
                Index Project
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>

    <!-- VIEW 2: PROJECT DETAIL & SYMBOL EXPLORER -->
    <div id="view-project" class="hidden">
      <a class="back-btn" onclick="navigateTo('/')">&larr; Back to Projects</a>

      <!-- Project Header Card -->
      <div class="card">
        <div style="display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 16px;">
          <div>
            <h1 id="detail-project-name" style="font-size: 24px; font-weight: 700; margin-bottom: 8px;">Project</h1>
            <div style="display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: var(--text-dim);">
              <div>Root path: <span id="detail-root-path" class="mono" style="color: var(--text);"></span></div>
              <div>Database: <span id="detail-db-path" class="mono" style="color: var(--text);"></span></div>
              <div>Last indexed: <span id="detail-indexed-at" class="mono" style="color: var(--text);"></span></div>
            </div>
          </div>
          <div>
            <button class="btn btn-secondary" id="btn-reindex" onclick="handleReindex()">
              ↻ Re-index Project
            </button>
          </div>
        </div>
      </div>

      <!-- Stats Grid -->
      <div class="stats-grid">
        <div class="stat-card">
          <div class="stat-label">Files Scanned</div>
          <div class="stat-value" id="stat-files">-</div>
          <div class="stat-sub" id="stat-files-sub">Clean: - | Syntax: -</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">Symbols Extracted</div>
          <div class="stat-value" id="stat-symbols">-</div>
          <div class="stat-sub">Classes, traits, methods, functions</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">Total Edges</div>
          <div class="stat-value" id="stat-edges">-</div>
          <div class="stat-sub">Inheritance &amp; call relations</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">Calls Resolved In This Codebase</div>
          <div class="stat-value" id="stat-resolution">-</div>
          <div class="stat-sub" id="stat-resolution-sub">External: - | Unresolved: -</div>
          <div class="stat-sub mono" id="stat-resolution-langs" style="font-size: 11px;"></div>
        </div>
      </div>

      <!-- Symbol Intelligence Explorer Card -->
      <div class="card">
        <div class="card-title">Symbol Intelligence Explorer</div>
        <div class="card-subtitle">
          Search symbols by exact or partial name. Click any match to inspect its source code, callers, and callees inline.
        </div>

        <div class="search-box-row">
          <input type="text" id="input-symbol-search" class="form-input mono" placeholder="Search symbols (e.g. OrderService, OrderService::save)..." />
          <button class="btn btn-primary" id="btn-search-symbol" onclick="handleSearchSymbols()">Search</button>
        </div>

        <!-- Explorer Split Container -->
        <div class="explorer-container">
          <!-- Left: Matches List -->
          <div class="symbols-list">
            <div class="symbols-list-header">
              <span>Matching Symbols (<span id="count-matches">0</span>)</span>
            </div>
            <div id="list-matches-body">
              <div class="empty-placeholder">Search for a symbol above to explore matches.</div>
            </div>
          </div>

          <!-- Right: Inspector -->
          <div class="inspector">
            <div id="inspector-placeholder" class="empty-placeholder">
              Select a symbol from the search results to inspect source code, callers, and callees.
            </div>

            <div id="inspector-content" class="hidden">
              <div class="inspector-header">
                <div class="inspector-title" id="insp-fqn">FQN</div>
                <div class="inspector-sig" id="insp-sig">signature</div>
                <div class="inspector-meta">
                  <span>File: <span class="mono" id="insp-loc" style="color: var(--text);"></span></span>
                </div>
              </div>

              <!-- Tabs Navigation -->
              <div class="tabs-nav">
                <button class="tab-btn active" id="tab-btn-code" onclick="switchTab('code')">
                  Source Code
                </button>
                <button class="tab-btn" id="tab-btn-callers" onclick="switchTab('callers')">
                  Callers <span class="badge badge-purple" id="badge-callers-count">0</span>
                </button>
                <button class="tab-btn" id="tab-btn-callees" onclick="switchTab('callees')">
                  Callees <span class="badge badge-primary" id="badge-callees-count">0</span>
                </button>
              </div>

              <!-- Tab Pane: Code -->
              <div class="tab-pane active" id="tab-pane-code">
                <div class="code-container">
                  <div class="code-toolbar">
                    <button class="btn btn-secondary btn-sm" onclick="copyActiveCode()">Copy Code</button>
                  </div>
                  <pre class="code-view" id="code-content"><code>Loading code...</code></pre>
                </div>
              </div>

              <!-- Tab Pane: Callers -->
              <div class="tab-pane" id="tab-pane-callers">
                <div id="callers-content">
                  <table>
                    <thead>
                      <tr>
                        <th>Caller FQN</th>
                        <th>Location</th>
                        <th>Edge Type</th>
                      </tr>
                    </thead>
                    <tbody id="callers-table-body">
                      <tr><td colspan="3" class="empty-placeholder">No callers found.</td></tr>
                    </tbody>
                  </table>
                </div>
              </div>

              <!-- Tab Pane: Callees -->
              <div class="tab-pane" id="tab-pane-callees">
                <div id="callees-content">
                  <table>
                    <thead>
                      <tr>
                        <th>Callee / Expression</th>
                        <th>Location</th>
                        <th>Edge Type</th>
                      </tr>
                    </thead>
                    <tbody id="callees-table-body">
                      <tr><td colspan="3" class="empty-placeholder">No callees found.</td></tr>
                    </tbody>
                  </table>
                </div>
              </div>

            </div>
          </div>
        </div>

      </div>
    </div>

  </main>

  <!-- Modal Loading State for Indexing / Re-indexing -->
  <div class="modal-backdrop" id="loading-modal">
    <div class="modal-box">
      <div class="spinner"></div>
      <div class="modal-title" id="loading-title">Indexing Project...</div>
      <div class="modal-desc" id="loading-desc">
        Running two-pass AST extraction and call graph resolution. This may take ~1 minute for large projects. Please keep this tab open.
      </div>
      <div class="modal-timer" id="loading-timer">Elapsed: 00:00</div>
    </div>
  </div>

  <!-- Toast Notification -->
  <div class="toast" id="toast">Notification</div>

  <script>
    // State
    let currentProject = null;
    let currentMatches = [];
    let selectedSymbol = null;
    let activeCodeRaw = '';
    let timerInterval = null;
    let timerStart = 0;

    // Toast helper
    function showToast(msg) {
      const toast = document.getElementById('toast');
      toast.textContent = msg;
      toast.classList.add('show');
      setTimeout(() => toast.classList.remove('show'), 3000);
    }

    // Modal timer
    function startLoadingModal(title, desc) {
      document.getElementById('loading-title').textContent = title || 'Indexing Project...';
      document.getElementById('loading-desc').textContent = desc || 'Running two-pass AST extraction and call graph resolution. Please wait...';
      const timerEl = document.getElementById('loading-timer');
      timerStart = Date.now();
      timerEl.textContent = 'Elapsed: 00:00';
      if (timerInterval) clearInterval(timerInterval);
      timerInterval = setInterval(() => {
        const secs = Math.floor((Date.now() - timerStart) / 1000);
        const m = String(Math.floor(secs / 60)).padStart(2, '0');
        const s = String(secs % 60).padStart(2, '0');
        timerEl.textContent = `Elapsed: ${m}:${s}`;
      }, 1000);
      document.getElementById('loading-modal').classList.add('active');
    }

    function stopLoadingModal() {
      if (timerInterval) clearInterval(timerInterval);
      document.getElementById('loading-modal').classList.remove('active');
    }

    // HTML escape helper
    function escapeHtml(str) {
      if (!str) return '';
      return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
    }

    // Routing
    function navigateTo(path, push = true) {
      if (push) {
        history.pushState(null, '', path);
      }
      handleRoute();
    }

    window.addEventListener('popstate', () => {
      handleRoute();
    });

    function handleRoute() {
      const path = window.location.pathname;
      if (path.startsWith('/project/')) {
        const name = decodeURIComponent(path.replace('/project/', '').replace(/\/$/, ''));
        if (name) {
          showProjectView(name);
          return;
        }
      }
      showDashboardView();
    }

    // Dashboard View
    function showDashboardView() {
      currentProject = null;
      document.title = 'PHP Code-Graph Memory — Dashboard';
      document.getElementById('view-dashboard').classList.remove('hidden');
      document.getElementById('view-project').classList.add('hidden');
      loadProjects();
    }

    async function loadProjects() {
      const tbody = document.getElementById('projects-table-body');
      try {
        const res = await fetch('/api/projects');
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const projects = data.projects || [];
        document.getElementById('project-count-badge').textContent = `${projects.length} project${projects.length === 1 ? '' : 's'}`;

        if (projects.length === 0) {
          tbody.innerHTML = '<tr><td colspan="8" class="empty-placeholder">No projects registered yet. Use the form below to index a project.</td></tr>';
          return;
        }

        tbody.innerHTML = projects.map(p => {
          const resVal = parseFloat(p.internal_pct);
          let badgeClass = 'badge-neutral';
          if (!isNaN(resVal)) {
            badgeClass = resVal >= 70 ? 'badge-success' : (resVal >= 50 ? 'badge-warning' : 'badge-danger');
          }
          return `
            <tr>
              <td>
                <a href="/project/${encodeURIComponent(p.name)}" class="table-link" onclick="event.preventDefault(); navigateTo('/project/${encodeURIComponent(p.name)}');">
                  ${escapeHtml(p.name)}
                </a>
              </td>
              <td class="text-right mono">${(p.files || 0).toLocaleString()}</td>
              <td class="text-right mono">${(p.symbols || 0).toLocaleString()}</td>
              <td class="text-right mono">${(p.edges || 0).toLocaleString()}</td>
              <td class="text-right mono">${escapeHtml(p.resolved_ratio || 'N/A')}</td>
              <td class="text-right"><span class="badge ${badgeClass}">${escapeHtml(p.internal_pct || 'N/A')}</span></td>
              <td class="mono" style="font-size: 12px; color: var(--text-dim);">${escapeHtml(p.indexed_at || '')}</td>
              <td class="text-right">
                <button class="btn btn-secondary btn-sm" onclick="navigateTo('/project/${encodeURIComponent(p.name)}')">View &rarr;</button>
              </td>
            </tr>
          `;
        }).join('');
      } catch (err) {
        tbody.innerHTML = `<tr><td colspan="8" class="empty-placeholder" style="color: var(--danger);">Failed to load projects: ${escapeHtml(err.message)}</td></tr>`;
      }
    }

    async function handleAddProject(e) {
      e.preventDefault();
      const alertEl = document.getElementById('add-alert');
      alertEl.classList.add('hidden');

      const name = document.getElementById('input-proj-name').value.trim();
      const path = document.getElementById('input-proj-path').value.trim();

      if (!name || !path) {
        alertEl.textContent = 'Project name and absolute root path are required.';
        alertEl.classList.remove('hidden');
        return;
      }

      startLoadingModal(
        `Indexing '${name}'...`,
        `Scanning PHP files in '${path}', building AST, and resolving call graph hierarchy. This is a blocking process. Please wait...`
      );

      try {
        const res = await fetch('/api/projects', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CGM-Request': '1' },
          body: JSON.stringify({ name, path })
        });
        const data = await res.json();
        stopLoadingModal();

        if (!res.ok) {
          alertEl.textContent = data.error || `Indexing failed with HTTP ${res.status}`;
          alertEl.classList.remove('hidden');
          return;
        }

        showToast(`Successfully indexed '${name}'!`);
        document.getElementById('input-proj-name').value = '';
        document.getElementById('input-proj-path').value = '';
        navigateTo(`/project/${encodeURIComponent(name)}`);
      } catch (err) {
        stopLoadingModal();
        alertEl.textContent = `Error: ${err.message}`;
        alertEl.classList.remove('hidden');
      }
    }

    // Project Detail View
    async function showProjectView(name) {
      currentProject = name;
      document.title = `${name} — PHP Code-Graph Memory`;
      document.getElementById('view-dashboard').classList.add('hidden');
      document.getElementById('view-project').classList.remove('hidden');

      // Reset explorer state
      document.getElementById('input-symbol-search').value = '';
      document.getElementById('count-matches').textContent = '0';
      document.getElementById('list-matches-body').innerHTML = '<div class="empty-placeholder">Search for a symbol above to explore matches.</div>';
      document.getElementById('inspector-content').classList.add('hidden');
      document.getElementById('inspector-placeholder').classList.remove('hidden');

      await loadProjectStats(name);
    }

    async function loadProjectStats(name) {
      try {
        const res = await fetch(`/api/projects/${encodeURIComponent(name)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const p = data.project;

        document.getElementById('detail-project-name').textContent = p.name;
        document.getElementById('detail-root-path').textContent = p.root_path;
        document.getElementById('detail-db-path').textContent = p.db_path;
        document.getElementById('detail-indexed-at').textContent = p.indexed_at;

        document.getElementById('stat-files').textContent = (p.files || 0).toLocaleString();
        document.getElementById('stat-files-sub').textContent = `Clean: ${(p.clean_parse_files || 0).toLocaleString()} (${p.clean_parse_pct}) | Syntax: ${(p.error_parse_files || 0).toLocaleString()} (${p.syntax_error_pct})`;

        document.getElementById('stat-symbols').textContent = (p.symbols || 0).toLocaleString();
        document.getElementById('stat-edges').textContent = (p.edges || 0).toLocaleString();

        // Three buckets, never the bare "resolved" ratio: part of it points
        // outside the index (PHP built-ins, excluded code).
        document.getElementById('stat-resolution').textContent = p.internal_pct || 'N/A';
        document.getElementById('stat-resolution-sub').textContent =
          `In codebase: ${(p.internal_edges || 0).toLocaleString()} | External: ${(p.external_edges || 0).toLocaleString()} (${p.external_pct}) | Unresolved: ${(p.unresolved_edges || 0).toLocaleString()} (${p.unresolved_pct})`;
        document.getElementById('stat-resolution-langs').textContent = (p.language_lines || []).join('\n');
        document.getElementById('stat-resolution-langs').style.whiteSpace = 'pre-line';
      } catch (err) {
        showToast(`Failed to load project info: ${err.message}`);
      }
    }

    async function handleReindex() {
      if (!currentProject) return;
      if (!confirm(`Re-index project '${currentProject}'? This will re-scan the codebase and re-build the call graph.`)) {
        return;
      }

      startLoadingModal(
        `Re-indexing '${currentProject}'...`,
        'Re-scanning codebase files, extracting symbols, and resolving call graph. Please wait...'
      );

      try {
        const res = await fetch(`/api/projects/${encodeURIComponent(currentProject)}/reindex`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CGM-Request': '1' },
          body: '{}'
        });
        const data = await res.json();
        stopLoadingModal();

        if (!res.ok) {
          alert(`Re-indexing failed: ${data.error || res.statusText}`);
          return;
        }

        showToast(`Successfully re-indexed '${currentProject}'!`);
        await loadProjectStats(currentProject);
      } catch (err) {
        stopLoadingModal();
        alert(`Error during re-indexing: ${err.message}`);
      }
    }

    // Symbol Search & Inspector
    function quickSearch(sym) {
      document.getElementById('input-symbol-search').value = sym;
      handleSearchSymbols();
    }

    // FQNs travel in data-fqn attributes, never inside an inline handler: a JS
    // string literal ate the backslashes of `App\Service\Order::save`, and a
    // quote in an indexed name or path ended the string.
    document.addEventListener('click', (e) => {
      const link = e.target.closest('[data-fqn]');
      if (link) quickSearch(link.dataset.fqn);
    });

    // Call sites with an unknown receiver whose method name matches. Shown only
    // when one class declares the name (as the CLI's MAYBE rows); otherwise a count.
    function possibleRows(possible) {
      if (!possible || !possible.total) return '';
      const n = possible.total.toLocaleString();
      if (possible.declared_in !== 1) {
        return `<tr><td colspan="3" class="empty-placeholder">${n} more call site${possible.total === 1 ? '' : 's'} of -&gt;${escapeHtml(possible.name)}() with an unknown receiver; the name is declared in ${possible.declared_in} classes, so they are not attributed.</td></tr>`;
      }
      const head = `<tr><td colspan="3" class="empty-placeholder">Possible callers (${n}): receiver type unknown, but ${escapeHtml(possible.name)} is declared only in this class.</td></tr>`;
      const rows = possible.edges.map(c => `
            <tr>
              <td>
                <a class="sym-link mono" data-fqn="${escapeHtml(c.from_fqn)}">${escapeHtml(c.from_fqn)}</a>
                <div class="mono" style="font-size: 11px; color: var(--text-dim);">${escapeHtml(c.raw_expression)}</div>
              </td>
              <td class="mono" style="font-size: 12px; color: var(--text-dim);">${escapeHtml(c.file)}:${c.line}</td>
              <td><span class="badge badge-warning">MAYBE</span></td>
            </tr>`).join('');
      const more = possible.truncated
        ? `<tr><td colspan="3" class="empty-placeholder">Showing ${possible.returned.toLocaleString()} of ${n} possible callers. Use the CLI with --limit 0 for all.</td></tr>`
        : '';
      return head + rows + more;
    }

    document.getElementById('input-symbol-search').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') handleSearchSymbols();
    });

    async function handleSearchSymbols() {
      if (!currentProject) return;
      const q = document.getElementById('input-symbol-search').value.trim();
      const listEl = document.getElementById('list-matches-body');

      if (!q) {
        listEl.innerHTML = '<div class="empty-placeholder">Enter a symbol name or query to search.</div>';
        document.getElementById('count-matches').textContent = '0';
        return;
      }

      listEl.innerHTML = '<div class="empty-placeholder">Searching symbols...</div>';

      try {
        const res = await fetch(`/api/projects/${encodeURIComponent(currentProject)}/find?q=${encodeURIComponent(q)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        currentMatches = data.symbols || [];
        const matchTotal = data.total != null ? data.total : currentMatches.length;
        document.getElementById('count-matches').textContent = matchTotal.toLocaleString();

        if (currentMatches.length === 0) {
          listEl.innerHTML = `<div class="empty-placeholder">No symbols found matching "${escapeHtml(q)}".</div>`;
          document.getElementById('inspector-content').classList.add('hidden');
          document.getElementById('inspector-placeholder').classList.remove('hidden');
          return;
        }

        listEl.innerHTML = currentMatches.map((s, idx) => `
          <div class="symbol-item ${idx === 0 ? 'active' : ''}" data-idx="${idx}" onclick="selectSymbol(${idx})">
            <div class="sym-fqn">${escapeHtml(s.fqn)}</div>
            <div class="sym-sig">${escapeHtml(s.signature || '')}</div>
            <div class="sym-loc">${escapeHtml(s.file)}:${s.line_start}-${s.line_end}</div>
          </div>
        `).join('') + (data.truncated
          ? `<div class="empty-placeholder">Showing ${currentMatches.length.toLocaleString()} of ${matchTotal.toLocaleString()} matches. Narrow the query to see the rest.</div>`
          : '');

        // Automatically select the first symbol
        selectSymbol(0);
      } catch (err) {
        listEl.innerHTML = `<div class="empty-placeholder" style="color: var(--danger);">Search failed: ${escapeHtml(err.message)}</div>`;
      }
    }

    async function selectSymbol(idx) {
      if (!currentMatches[idx]) return;
      selectedSymbol = currentMatches[idx];

      // Update active list item
      document.querySelectorAll('.symbol-item').forEach(el => el.classList.remove('active'));
      const activeEl = document.querySelector(`.symbol-item[data-idx="${idx}"]`);
      if (activeEl) activeEl.classList.add('active');

      document.getElementById('inspector-placeholder').classList.add('hidden');
      document.getElementById('inspector-content').classList.remove('hidden');

      document.getElementById('insp-fqn').textContent = selectedSymbol.fqn;
      document.getElementById('insp-sig').textContent = selectedSymbol.signature || '';
      document.getElementById('insp-loc').textContent = `${selectedSymbol.file}:${selectedSymbol.line_start}-${selectedSymbol.line_end}`;

      // Reset tab views
      document.getElementById('code-content').textContent = 'Loading source code...';
      document.getElementById('badge-callers-count').textContent = '...';
      document.getElementById('badge-callees-count').textContent = '...';
      document.getElementById('callers-table-body').innerHTML = '<tr><td colspan="3" class="empty-placeholder">Loading callers...</td></tr>';
      document.getElementById('callees-table-body').innerHTML = '<tr><td colspan="3" class="empty-placeholder">Loading callees...</td></tr>';

      // Parallel fetch for code, callers, callees
      const fqnEnc = encodeURIComponent(selectedSymbol.fqn);
      const projEnc = encodeURIComponent(currentProject);

      const [codeRes, callersRes, calleesRes] = await Promise.allSettled([
        fetch(`/api/projects/${projEnc}/code?fqn=${fqnEnc}`
              + `&file=${encodeURIComponent(selectedSymbol.file)}`
              + `&line_start=${selectedSymbol.line_start}`).then(r => r.json()),
        fetch(`/api/projects/${projEnc}/callers?fqn=${fqnEnc}`).then(r => r.json()),
        fetch(`/api/projects/${projEnc}/callees?fqn=${fqnEnc}`).then(r => r.json())
      ]);

      // Handle Code
      if (codeRes.status === 'fulfilled' && codeRes.value && codeRes.value.code) {
        const cv = codeRes.value;
        const warn = [];
        if (cv.stale) {
          warn.push(`// [cgm warning] ${cv.file} changed since indexing; lines ${cv.line_start}-${cv.line_end} may be stale. Re-index.`);
        }
        if (cv.ambiguous && cv.alternatives && cv.alternatives.length) {
          warn.push(`// [cgm warning] declared in ${cv.alternatives.length + 1} places; showing ${cv.file}:${cv.line_start}-${cv.line_end}. Others: ${cv.alternatives.map(a => a.location).join(', ')}`);
        }
        activeCodeRaw = cv.code;
        document.getElementById('code-content').textContent =
          warn.length ? warn.join('\n') + '\n' + cv.code : cv.code;
      } else {
        activeCodeRaw = '';
        const errMsg = (codeRes.status === 'fulfilled' && codeRes.value && codeRes.value.error) || 'Failed to load source code.';
        document.getElementById('code-content').textContent = `// ${errMsg}`;
      }

      // Handle Callers
      if (callersRes.status === 'fulfilled' && callersRes.value && callersRes.value.callers) {
        const callers = callersRes.value.callers;
        const callersTotal = callersRes.value.total != null ? callersRes.value.total : callers.length;
        document.getElementById('badge-callers-count').textContent = callersTotal.toLocaleString();
        const maybe = possibleRows(callersRes.value.possible);
        if (callers.length === 0) {
          document.getElementById('callers-table-body').innerHTML = '<tr><td colspan="3" class="empty-placeholder">No callers found for this symbol.</td></tr>' + maybe;
        } else {
          document.getElementById('callers-table-body').innerHTML = callers.map(c => `
            <tr>
              <td>
                <a class="sym-link mono" data-fqn="${escapeHtml(c.from_fqn)}">${escapeHtml(c.from_fqn)}</a>
              </td>
              <td class="mono" style="font-size: 12px; color: var(--text-dim);">${escapeHtml(c.file)}:${c.line}</td>
              <td><span class="badge badge-purple">${escapeHtml(c.edge_type)}</span></td>
            </tr>
          `).join('') + truncationRow(callersRes.value, 'callers') + maybe;
        }
      } else {
        document.getElementById('badge-callers-count').textContent = '0';
        document.getElementById('callers-table-body').innerHTML = '<tr><td colspan="3" class="empty-placeholder">Error loading callers.</td></tr>';
      }

      // Handle Callees
      if (calleesRes.status === 'fulfilled' && calleesRes.value && calleesRes.value.callees) {
        const callees = calleesRes.value.callees;
        const calleesTotal = calleesRes.value.total != null ? calleesRes.value.total : callees.length;
        document.getElementById('badge-callees-count').textContent = calleesTotal.toLocaleString();
        if (callees.length === 0) {
          document.getElementById('callees-table-body').innerHTML = '<tr><td colspan="3" class="empty-placeholder">No callees found (no outgoing calls).</td></tr>';
        } else {
          document.getElementById('callees-table-body').innerHTML = callees.map(c => {
            const isUnresolved = c.edge_type === 'DYNAMIC_UNRESOLVED' || !c.to_fqn;
            const badgeClass = isUnresolved ? 'badge-warning' : 'badge-success';
            const targetHtml = isUnresolved
              ? `<span class="mono" style="color: #fbbf24;">${escapeHtml(c.to_fqn || c.raw_expression || 'unresolved')}</span>`
              : `<a class="sym-link mono" data-fqn="${escapeHtml(c.to_fqn)}">${escapeHtml(c.to_fqn)}</a>`;
            return `
              <tr>
                <td>${targetHtml}</td>
                <td class="mono" style="font-size: 12px; color: var(--text-dim);">${escapeHtml(c.file)}:${c.line}</td>
                <td><span class="badge ${badgeClass}">${escapeHtml(c.edge_type)}</span></td>
              </tr>
            `;
          }).join('') + truncationRow(calleesRes.value, 'callees');
        }
      } else {
        document.getElementById('badge-callees-count').textContent = '0';
        document.getElementById('callees-table-body').innerHTML = '<tr><td colspan="3" class="empty-placeholder">Error loading callees.</td></tr>';
      }
    }

    // Results are capped server-side so a hot symbol cannot dump megabytes into
    // the page; make the cap visible rather than silently showing a partial list.
    function truncationRow(payload, noun) {
      if (!payload || !payload.truncated) return '';
      const shown = (payload.offset || 0) + (payload.returned || 0);
      return `<tr><td colspan="3" class="empty-placeholder">Showing ${shown.toLocaleString()} of ${payload.total.toLocaleString()} ${noun}. Use the CLI with --offset ${shown} to page further.</td></tr>`;
    }

    function switchTab(tab) {
      document.querySelectorAll('.tab-btn').forEach(btn => btn.classList.remove('active'));
      document.querySelectorAll('.tab-pane').forEach(pane => pane.classList.remove('active'));

      document.getElementById(`tab-btn-${tab}`).classList.add('active');
      document.getElementById(`tab-pane-${tab}`).classList.add('active');
    }

    function copyActiveCode() {
      if (!activeCodeRaw) return;
      navigator.clipboard.writeText(activeCodeRaw).then(() => {
        showToast('Code copied to clipboard!');
      }).catch(() => {
        showToast('Failed to copy to clipboard.');
      });
    }

    // Initialize router on boot
    handleRoute();
  </script>
</body>
</html>
"""


def _int_param(params: Dict[str, List[str]], name: str, default: Optional[int]) -> Optional[int]:
    """Parses an integer query parameter, falling back to default when absent or malformed."""
    raw = params.get(name, [None])[0]
    if raw is None or raw == '':
        return default
    try:
        return int(raw)
    except ValueError:
        return default


class _DashboardHandlerBody:
    """
    HTTP Request Handler for local Web Dashboard and internal JSON API.

    The body only: dashboard_handler_class() mixes it with
    BaseHTTPRequestHandler on first use, so a CLI query does not import
    http.server (~25 ms of start-up).
    """

    server_version = "CGM-Dashboard/1.0"

    # Hosts this dashboard will answer to. Binding to 127.0.0.1 keeps the port
    # off the network but does not by itself stop DNS rebinding: a malicious
    # page can point a hostname it controls at 127.0.0.1, at which point the
    # browser treats the dashboard as same-origin and the page can read
    # /api/projects/<name>/code -- i.e. project source -- and POST to trigger
    # indexing of arbitrary paths. Checking Host closes that.
    allowed_hosts: Set[str] = set()

    def _host_allowed(self) -> bool:
        host = self.headers.get('Host', '')
        hostname = host.rsplit(':', 1)[0].strip('[]').lower() if host else ''
        return hostname in self.allowed_hosts

    def _post_rejection(self) -> Optional[Tuple[int, str]]:
        """
        CSRF guard for the POSTs that start indexing. A page on another
        localhost port (a dev server, say) used to pass the hostname-only Origin
        check, and a text/plain POST needs no CORS preflight, so it could index
        any path. Now:
          * X-CGM-Request: 1 is required. The SPA sends it; any cross-origin
            page that adds it triggers a preflight this server never answers,
            and a request with no Origin at all is covered too.
          * An Origin must be this server's own: http, a local hostname, and
            the port it listens on.
          * The body must be declared application/json.
        """
        if self.headers.get('X-CGM-Request') != '1':
            return 403, "Rejected: missing X-CGM-Request header (only the dashboard may POST)."
        origin = self.headers.get('Origin')
        if origin:
            parsed = urllib.parse.urlparse(origin)
            try:
                port = parsed.port or 80
            except ValueError:
                port = None
            if (parsed.scheme != 'http' or (parsed.hostname or '').lower() not in self.allowed_hosts
                    or port != self.server.server_address[1]):
                return 403, f"Rejected: cross-origin request from '{origin}'."
        ctype = (self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
        if ctype != 'application/json':
            return 415, "Rejected: the request body must be Content-Type: application/json."
        return None

    def _reject_host(self) -> None:
        self.send_error_json(
            "Rejected: unexpected Host header. The dashboard only answers to "
            "localhost (DNS rebinding protection).",
            status=403
        )

    def log_message(self, format, *args):
        # Clean timestamped console log for dashboard requests
        sys.stderr.write(f"[{datetime.now().strftime('%H:%M:%S')}] {self.address_string()} - {format % args}\n")

    def send_json(self, data: Any, status: int = 200) -> None:
        """Sends a JSON response with proper headers."""
        content = json.dumps(data, indent=2).encode('utf-8')
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.end_headers()
        self.wfile.write(content)

    def send_html(self, html: str, status: int = 200) -> None:
        """Sends an HTML response with proper headers."""
        content = html.encode('utf-8')
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.end_headers()
        self.wfile.write(content)

    def send_error_json(self, message: str, status: int = 400) -> None:
        """Sends a structured JSON error response."""
        self.send_json({"error": message}, status=status)

    # The API takes small JSON objects; a malformed or hostile Content-Length
    # should not turn into an arbitrary allocation.
    MAX_BODY_BYTES = 64 * 1024

    def _read_json_body(self) -> Optional[dict]:
        """Reads a bounded JSON request body. Sends the error response itself."""
        try:
            length = int(self.headers.get('Content-Length', 0) or 0)
        except ValueError:
            self.send_error_json("Invalid Content-Length header.", status=400)
            return None
        if length < 0 or length > self.MAX_BODY_BYTES:
            self.send_error_json(
                f"Request body too large (limit {self.MAX_BODY_BYTES} bytes).", status=413)
            return None
        body = self.rfile.read(length) if length else b''
        if not body:
            return {}
        try:
            payload = json.loads(body.decode('utf-8'))
        except Exception as e:
            self.send_error_json(f"Invalid JSON body: {e}", status=400)
            return None
        if not isinstance(payload, dict):
            self.send_error_json("Request body must be a JSON object.", status=400)
            return None
        return payload

    def _get_project_db(self, project_name: str) -> Optional[str]:
        """Resolves database path for project from registry or sends error response."""
        registry = load_registry()
        if project_name not in registry:
            self.send_error_json(f"Project '{project_name}' not found in registry.", status=404)
            return None
        db_path = registry[project_name].get("db_path", "")
        if not db_path or not os.path.exists(db_path):
            self.send_error_json(f"Database for project '{project_name}' not found at '{db_path}'.", status=404)
            return None
        return db_path

    def do_GET(self) -> None:
        """Handles HTTP GET requests."""
        if not self._host_allowed():
            self._reject_host()
            return
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path).rstrip('/')
        if not path:
            path = '/'
        query_params = urllib.parse.parse_qs(parsed.query)

        # 1. UI Web Pages: Root and Project Detail
        if path == '/' or path.startswith('/project/'):
            self.send_html(HTML_DASHBOARD)
            return

        # 2. Internal JSON API Routes
        if path.startswith('/api/'):
            parts = [p for p in path.split('/') if p]

            # GET /api/projects
            if len(parts) == 2 and parts[1] == 'projects':
                registry = load_registry()
                projects = []
                for name in sorted(registry.keys()):
                    data = registry[name]
                    files = data.get("files", 0)
                    syms = data.get("symbols", 0)
                    edges = data.get("edges", 0)
                    res = data.get("resolved_edges", 0)
                    ratio_str = f"{res / edges * 100:.1f}%" if edges > 0 else "N/A"
                    projects.append({
                        "name": name,
                        "root_path": data.get("root_path", ""),
                        "db_path": data.get("db_path", ""),
                        "indexed_at": data.get("indexed_at", ""),
                        "files": files,
                        "symbols": syms,
                        "edges": edges,
                        "resolved_edges": res,
                        "unresolved_edges": data.get("unresolved_edges", 0),
                        "clean_parse_files": data.get("clean_parse_files", 0),
                        "error_parse_files": data.get("error_parse_files", 0),
                        "resolved_ratio": ratio_str,
                        **registry_buckets(data),
                    })
                self.send_json({"projects": projects})
                return

            # GET /api/projects/<name>
            if len(parts) == 3 and parts[1] == 'projects':
                project_name = parts[2]
                registry = load_registry()
                if project_name not in registry:
                    self.send_error_json(f"Project '{project_name}' not found in registry.", status=404)
                    return
                data = registry[project_name]
                files = data.get("files", 0)
                clean = data.get("clean_parse_files", 0)
                syntax_err = data.get("error_parse_files", 0)
                syms = data.get("symbols", 0)
                edges = data.get("edges", 0)
                res = data.get("resolved_edges", 0)
                unres = data.get("unresolved_edges", 0)

                clean_pct = f"{clean / files * 100:.1f}%" if files > 0 else "N/A"
                syntax_pct = f"{syntax_err / files * 100:.1f}%" if files > 0 else "N/A"
                res_pct = f"{res / edges * 100:.1f}%" if edges > 0 else "N/A"
                unres_pct = f"{unres / edges * 100:.1f}%" if edges > 0 else "N/A"

                self.send_json({
                    "project": {
                        "name": project_name,
                        "root_path": data.get("root_path", ""),
                        "db_path": data.get("db_path", ""),
                        "indexed_at": data.get("indexed_at", ""),
                        "files": files,
                        "clean_parse_files": clean,
                        "clean_parse_pct": clean_pct,
                        "error_parse_files": syntax_err,
                        "syntax_error_pct": syntax_pct,
                        "symbols": syms,
                        "edges": edges,
                        "resolved_edges": res,
                        "resolved_pct": res_pct,
                        "unresolved_edges": unres,
                        "unresolved_pct": unres_pct,
                        **registry_buckets(data),
                    }
                })
                return

            # GET /api/projects/<name>/<action>
            if len(parts) == 4 and parts[1] == 'projects':
                project_name = parts[2]
                action = parts[3]

                if action == 'find':
                    q = query_params.get('q', [''])[0] or query_params.get('query', [''])[0]
                    db_path = self._get_project_db(project_name)
                    if not db_path:
                        return
                    if not q:
                        self.send_json({"query": "", "total": 0, "symbols": []})
                        return
                    try:
                        raw_types = query_params.get('type', [''])[0]
                        types = [t.strip() for t in raw_types.split(',')
                                 if t.strip() in SYMBOL_TYPES] or None
                        result = find_symbols(
                            db_path, q,
                            _int_param(query_params, 'limit', None),
                            _int_param(query_params, 'offset', 0) or 0,
                            types,
                        )
                        result["raw"] = format_find(result)
                        self.send_json(result)
                    except Exception as e:
                        self.send_error_json(f"Find query error: {e}", status=500)
                    return

                elif action == 'file':
                    path = query_params.get('path', [''])[0]
                    if not path:
                        self.send_error_json("Missing required parameter 'path'.", status=400)
                        return
                    db_path = self._get_project_db(project_name)
                    if not db_path:
                        return
                    try:
                        result = list_file_symbols(
                            db_path, path,
                            _int_param(query_params, 'limit', None),
                            _int_param(query_params, 'offset', 0) or 0,
                        )
                        result["raw"] = format_symbol_list(result)
                        self.send_json(result)
                    except Exception as e:
                        self.send_error_json(f"File query error: {e}", status=500)
                    return

                elif action in ('impl', 'uses'):
                    fqn = query_params.get('fqn', [''])[0] or query_params.get('symbol', [''])[0]
                    if not fqn:
                        self.send_error_json("Missing required parameter 'fqn'.", status=400)
                        return
                    db_path = self._get_project_db(project_name)
                    if not db_path:
                        return
                    try:
                        fetch = get_implementors if action == 'impl' else get_supertypes
                        direction = 'to' if action == 'impl' else 'from'
                        result = fetch(
                            db_path, fqn,
                            _int_param(query_params, 'limit', None),
                            _int_param(query_params, 'offset', 0) or 0,
                        )
                        result["raw"] = format_relations(result, direction)
                        result["relations"] = result["edges"]
                        self.send_json(result)
                    except Exception as e:
                        self.send_error_json(f"Error retrieving relations: {e}", status=500)
                    return

                elif action == 'code':
                    fqn = query_params.get('fqn', [''])[0] or query_params.get('symbol', [''])[0]
                    if not fqn:
                        self.send_error_json("Missing required parameter 'fqn'.", status=400)
                        return
                    db_path = self._get_project_db(project_name)
                    if not db_path:
                        return
                    try:
                        result = get_symbol_code(
                            db_path, fqn,
                            query_params.get('file', [None])[0],
                            _int_param(query_params, 'line_start', None),
                        )
                        self.send_json(result)
                    except ValueError as e:
                        self.send_error_json(str(e), status=404)
                    except FileNotFoundError as e:
                        self.send_error_json(str(e), status=404)
                    except Exception as e:
                        self.send_error_json(f"Error retrieving source code: {e}", status=500)
                    return

                elif action == 'callers':
                    fqn = query_params.get('fqn', [''])[0] or query_params.get('symbol', [''])[0]
                    if not fqn:
                        self.send_error_json("Missing required parameter 'fqn'.", status=400)
                        return
                    db_path = self._get_project_db(project_name)
                    if not db_path:
                        return
                    try:
                        result = get_callers(
                            db_path, fqn,
                            _int_param(query_params, 'limit', None),
                            _int_param(query_params, 'offset', 0) or 0,
                        )
                        result["raw"] = format_callers(result)
                        result["callers"] = result["edges"]
                        self.send_json(result)
                    except Exception as e:
                        self.send_error_json(f"Error retrieving callers: {e}", status=500)
                    return

                elif action == 'callees':
                    fqn = query_params.get('fqn', [''])[0] or query_params.get('symbol', [''])[0]
                    if not fqn:
                        self.send_error_json("Missing required parameter 'fqn'.", status=400)
                        return
                    db_path = self._get_project_db(project_name)
                    if not db_path:
                        return
                    try:
                        result = get_callees(
                            db_path, fqn,
                            _int_param(query_params, 'limit', None),
                            _int_param(query_params, 'offset', 0) or 0,
                        )
                        result["raw"] = format_callees(result)
                        result["callees"] = result["edges"]
                        self.send_json(result)
                    except Exception as e:
                        self.send_error_json(f"Error retrieving callees: {e}", status=500)
                    return

        self.send_error(404, "Not Found")

    def do_POST(self) -> None:
        """Handles HTTP POST requests."""
        if not self._host_allowed():
            self._reject_host()
            return
        rejection = self._post_rejection()
        if rejection:
            self.send_error_json(rejection[1], status=rejection[0])
            return
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path).rstrip('/')
        if not path:
            path = '/'

        parts = [p for p in path.split('/') if p]

        # POST /api/projects
        if len(parts) == 2 and parts[0] == 'api' and parts[1] == 'projects':
            payload = self._read_json_body()
            if payload is None:
                return

            name = str(payload.get("name", "")).strip()
            target_path = str(payload.get("path", "")).strip()

            if not name:
                self.send_error_json("Field 'name' is required.", status=400)
                return
            name_error = validate_project_name(name)
            if name_error:
                self.send_error_json(name_error, status=400)
                return
            if not target_path:
                self.send_error_json("Field 'path' is required.", status=400)
                return

            target_path = os.path.abspath(os.path.expanduser(target_path))
            if not os.path.exists(target_path):
                self.send_error_json(f"Target path '{target_path}' does not exist on disk.", status=400)
                return

            exclude = payload.get("exclude") or None
            if exclude is not None and not isinstance(exclude, list):
                self.send_error_json("Field 'exclude' must be a list of patterns.", status=400)
                return

            try:
                run_index(name, target_path, payload.get("jobs"), exclude,
                          bool(payload.get("incremental", False)))
                registry = load_registry()
                project_data = registry.get(name, {})
                self.send_json({
                    "status": "ok",
                    "message": f"Successfully indexed project '{name}'.",
                    "project": {"name": name, **project_data}
                })
            except CgmLockedError as e:
                self.send_error_json(str(e), status=409)
            except CgmError as e:
                self.send_error_json(str(e), status=400)
            except Exception as e:
                self.send_error_json(f"Indexing error: {e}", status=500)
            return

        # POST /api/projects/<name>/reindex
        if len(parts) == 4 and parts[0] == 'api' and parts[1] == 'projects' and parts[3] == 'reindex':
            project_name = parts[2]
            registry = load_registry()
            if project_name not in registry:
                self.send_error_json(f"Project '{project_name}' not found in registry.", status=404)
                return

            root_path = registry[project_name].get("root_path", "")
            if not root_path or not os.path.exists(root_path):
                self.send_error_json(f"Stored root path '{root_path}' does not exist on disk.", status=400)
                return

            payload = self._read_json_body()
            if payload is None:
                return
            stored_exclude = registry[project_name].get("exclude_patterns") or None

            try:
                run_index(project_name, root_path, payload.get("jobs"), stored_exclude,
                          bool(payload.get("incremental", False)))
                registry = load_registry()
                project_data = registry.get(project_name, {})
                self.send_json({
                    "status": "ok",
                    "message": f"Successfully re-indexed project '{project_name}'.",
                    "project": {"name": project_name, **project_data}
                })
            except CgmLockedError as e:
                self.send_error_json(str(e), status=409)
            except CgmError as e:
                self.send_error_json(str(e), status=400)
            except Exception as e:
                self.send_error_json(f"Re-indexing error: {e}", status=500)
            return

        self.send_error(404, "Not Found")


_DASHBOARD_HANDLER: Optional[type] = None


def dashboard_handler_class() -> type:
    """DashboardRequestHandler: the handler body on BaseHTTPRequestHandler (built once)."""
    global _DASHBOARD_HANDLER
    if _DASHBOARD_HANDLER is None:
        from http.server import BaseHTTPRequestHandler

        class DashboardRequestHandler(_DashboardHandlerBody, BaseHTTPRequestHandler):
            pass
        _DASHBOARD_HANDLER = DashboardRequestHandler
    return _DASHBOARD_HANDLER


def run_ui(port: int = 8420):
    """Starts the local web dashboard server bound strictly to 127.0.0.1."""
    host = "127.0.0.1"  # Hardcoded: strictly localhost-only, never 0.0.0.0 or LAN IP.
    server_address = (host, port)
    from http.server import ThreadingHTTPServer
    import webbrowser
    DashboardRequestHandler = dashboard_handler_class()
    DashboardRequestHandler.allowed_hosts = {"127.0.0.1", "localhost", "::1"}
    try:
        httpd = ThreadingHTTPServer(server_address, DashboardRequestHandler)
    except OSError as e:
        print(f"Error starting dashboard server on {host}:{port}: {e}", file=sys.stderr)
        sys.exit(1)

    url = f"http://{host}:{port}/"
    print(f"PHP Code-Graph Memory Dashboard running at {url}", flush=True)
    print("Bound strictly to 127.0.0.1 (localhost-only, zero network exposure).", flush=True)
    print("Host header restricted to localhost (DNS rebinding protection).", flush=True)
    print("Press Ctrl+C to stop.", flush=True)

    try:
        webbrowser.open(url)
    except Exception:
        pass

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down dashboard server...")
    finally:
        httpd.server_close()


# ==============================================================================
# Self-test (bundled fixture regression suite)
# ==============================================================================

SELFTEST_FIXTURE: Dict[str, str] = {
    'lib.php': '''<?php
namespace App;

use App\\Support\\Helper as H;

interface Renderable { public function render(); }

trait Loggable { public function log($m) { return $m; } }

class Widget implements Renderable {
    const KIND = 'widget';
    public string $label = '';
    protected static int $count = 0;

    use Loggable;

    public function render() { return $this->label; }
    public function sibling(): Widget { return new Widget(); }
    public function describe() {
        $this->log('x');
        return self::KIND;
    }
}

class FancyWidget extends Widget {
    public function render() { return parent::render() . '!'; }
}

class Factory {
    public static function make(): Widget { return new Widget(); }
}

enum Suit: string {
    case Hearts = 'H';
    case Spades = 'S';
    public function label(): string { return $this->name; }
}

function build(Widget $injected) {
    $a = new Widget();
    $a->render();
    $b = Factory::make();
    $b->render();
    $c = $a->sibling();
    $c->render();
    /** @var Widget $d */
    $d = mystery();
    $d->render();
    $injected->render();
    H::help();
    $unknown->whatever();
    Outside::helper();
    return strlen('builtin-should-be-dropped');
}

class Multiline {
    public function run($db) {
        return $db->query("
            SELECT very, long, statement
            FROM some_table
            WHERE this_expression_spans_multiple_lines = 1
        ");
    }
}
''',
    'support.php': '''<?php
namespace App\\Support;

class Helper {
    public static function help() { return 1; }
}
''',
    # \x0c (form feed) and \u2028 are line breaks to str.splitlines() but not to
    # build_line_offsets, which counts b'\n' only. Any disagreement shifts every
    # subsequent line index and makes `code` return the wrong region.
    'oddlines.php': '<?php\nclass Odd {\n\x0c    function target() { return "CORRECT"; }\n'
                    '    function after() { return "\u2028"; }\n    function last() { return 3; }\n}\n',
    'entry.php': '''<?php
require_once __DIR__ . '/lib.php';
include 'support.php';

$w = new \\App\\Widget();
$w->render();
''',
    # Legacy idioms that used to resolve wrongly: an upper-case `AS` alias, a
    # class name in the wrong case, `new static/self/parent`, functions called
    # with a leading backslash or unqualified inside a namespace.
    'legacy.php': '''<?php
namespace Legacy;

use App\\Support\\Helper AS Loud;
use function sprintf;

class Base {
    public static function create() { return new static(); }
    public function copy() { return new self(); }
}

class Child extends Base {
    public function again() { return new parent(); }
}

class Reporter {
    public function uniqueReportName() { return 1; }
    public function render() { return 2; }
}

function run($r, $arr) {
    Loud::help();
    loud::HELP();
    $r->uniqueReportName();
    $r->render();
    customTrim('x');
    \\array_pop($arr);
    \\Legacy\\run($r, $arr);
    sprintf('%s', 'imported built-in');
}
''',
    # `if (!function_exists())` / `if (!class_exists())` guards: how every
    # Laravel helper and most legacy helper files are written.
    'helpers.php': '''<?php
if (!function_exists('cgm_helper')) {
    /** Builds a widget. */
    function cgm_helper($x) { return \\App\\Factory::make(); }
}
if (!class_exists('GuardedThing')) {
    class GuardedThing { public function go() { return 1; } }
}
if (!function_exists('mb_substr')) {
    function mb_substr($s, $start) { return $s; }
}
cgm_helper(1);
mb_substr('polyfilled built-in', 1);
''',
    # Typed properties as receivers (`$this->prop->m()`), the dominant Laravel
    # DI shape: declared type, `@var`, constructor promotion and constructor
    # assignment; untyped or contradictory properties stay unresolved.
    'props.php': '''<?php
namespace Props;

use App\\Widget;
use App\\Support\\Helper as Aid;

class Repo { public function find() { return 1; } public function save() { return 2; } }
class Mailer { public function send() { return 1; } }

class Service {
    protected Repo $typed;
    /** @var Widget|null */
    protected $documented;
    protected $built;
    protected $injected;
    protected $untyped;
    protected $conflicted;

    public function __construct(private readonly Mailer $mailer, Aid $aid, $x) {
        $this->built = new Repo();
        $this->injected = $aid;
        $this->conflicted = new Repo();
        $this->conflicted = new Mailer();
    }

    public function work() {
        $this->typed->find();
        $this->documented->render();
        $this->mailer->send();
        $this->built->save();
        $this->injected->help();
        $this->untyped->find();
        $this->conflicted->find();
    }

    public function viaLocal() {
        $r = $this->typed;
        $r->save();
    }
}
''',
    # A subclass in another namespace, with a same-named class of its own: the
    # inherited property type must keep the declaring file's meaning.
    'props_child.php': '''<?php
namespace Other;

use Props\\Service;

class Repo { public function find() { return 'wrong'; } }

class SubService extends Service {
    public function more() { $this->typed->find(); }
}
''',
    # Laravel facades: `@see` first, then a `X::class` accessor; a container key
    # alone resolves nothing; the facade's own static methods stay on it.
    'facades.php': '''<?php
namespace Fx;

use Fx\\Contracts\\Gate as GateContract;

class Facade {
    public static function swap($instance) {}
    public static function __callStatic($method, $args) {}
}
class LogManager { public function error($m) {} }
/** @mixin Connection */
class DatabaseManager { public function connection() {} }
class Connection { public function table($t) {} public function raw($v) {} }
/** @mixin \\Fx\\Builder<\\Fx\\Model> */
class Model { public static function __callStatic($m, $a) {} }
class Builder { public function where($c) {} }
class Post extends Model {}
class RealGate implements GateContract { public function allows($a) {} }
class BillingService { public function charge() {} }
class CacheManager { public function get($k) {} }

/**
 * @method static void error(string $m)
 * @see \\Fx\\LogManager
 * @see \\Fx\\Other::helper()
 */
class Log extends Facade {
    protected static function getFacadeAccessor() { return 'log'; }
}
/** @see \\Fx\\DatabaseManager */
class DB extends Facade {
    protected static function getFacadeAccessor() { return 'db'; }
}
/** @see RealGate */
class Gate extends Facade {
    protected static function getFacadeAccessor() { return GateContract::class; }
}
class Billing extends Facade {
    protected static function getFacadeAccessor() { return BillingService::class; }
}
class Cache extends Facade {
    protected static function getFacadeAccessor() { return 'fx.cache'; }
}
class AuditLog extends Log {}
''',
    'facades_use.php': '''<?php
namespace App\\Http;

use Fx\\Log;
use Fx\\DB as Database;
use Fx\\Gate;
use Fx\\Billing;
use Fx\\Cache;
use Fx\\AuditLog;
use Fx\\Post;

class Checkout {
    public function pay() {
        Log::error('x');
        Database::table('orders');
        Database::connection();
        Gate::allows('pay');
        Billing::charge();
        Log::swap(null);
        Log::nothing();
        Cache::get('k');
        AuditLog::error('y');
        Database::raw('1');
        Post::where('id');
    }
}
''',
    # Laravel container. Framework code sits under vendor/ so the
    # project-over-vendor rule for bindings is exercised.
    'vendor/laravel/framework/src/Illuminate/framework.php': '''<?php
namespace Illuminate\\Container;
class Container {
    public function make($abstract) {}
    public function singleton($abstract, $concrete = null) {}
}

namespace Illuminate\\Foundation;
use Illuminate\\Container\\Container;
class Application extends Container {
    public function runningInConsole() {}
    public function registerCoreContainerAliases() {
        foreach ([
            'app' => [self::class, \\Illuminate\\Contracts\\Foundation\\Application::class],
            'log' => [\\Lx\\LogManager::class, \\Psr\\Log\\LoggerInterface::class],
            'events' => [\\Lx\\Dispatcher::class],
            'auth' => [\\Illuminate\\Auth\\AuthManager::class, \\Illuminate\\Contracts\\Auth\\Factory::class],
        ] as $key => $aliases) {
            foreach ($aliases as $alias) { $this->alias($key, $alias); }
        }
    }
}

namespace Illuminate\\Contracts\\Auth;
interface Factory { public function guard($name = null); }
interface Guard { public function user(); }

namespace Illuminate\\Auth;
/** @mixin \\Illuminate\\Contracts\\Auth\\Guard */
class AuthManager implements \\Illuminate\\Contracts\\Auth\\Factory {
    public function guard($name = null) {}
}

namespace Illuminate\\Support\\Facades;
class Facade {
    public static function defaultAliases() {
        return collect(['App' => App::class, 'Cache' => \\Lx\\CacheFacade::class]);
    }
}
class App extends Facade {
    protected static function getFacadeAccessor() { return 'app'; }
}

namespace Illuminate\\Support;
class ServiceProvider {
    /** @var \\Illuminate\\Foundation\\Application */
    protected $app;
}
''',
    'vendor/laravel/framework/src/Illuminate/Foundation/helpers.php': '''<?php
if (! function_exists('app')) {
    function app($abstract = null) {}
}
if (! function_exists('resolve')) {
    function resolve($name) {}
}
if (! function_exists('now')) {
    /** @return \\Illuminate\\Support\\Carbon */
    function now($tz = null) {}
}
if (! function_exists('redirect')) {
    /**
     * @return ($to is null ? \\Illuminate\\Routing\\Redirector : \\Illuminate\\Http\\RedirectResponse)
     */
    function redirect($to = null, $status = 302): Redirector|RedirectResponse {}
}
if (! function_exists('session')) {
    /** @return ($key is null ? \\Illuminate\\Session\\SessionManager : ($key is string ? mixed : null)) */
    function session($key = null, $default = null) {}
}
if (! function_exists('auth')) {
    /** @return \\Illuminate\\Contracts\\Auth\\Factory|\\Illuminate\\Contracts\\Auth\\Guard */
    function auth($guard = null) {}
}
''',
    # Eloquent: a cut-down framework with the docblocks Laravel 9 ships.
    'vendor/laravel/framework/src/Illuminate/Database/eloquent.php': '''<?php
namespace Illuminate\\Database\\Query;
class Builder {
    /** @return $this */
    public function select($c) { return $this; }
    public function count() { return 0; }
    /** @return $this */
    public function dynamicWhere($method, $parameters) { return $this; }
}
namespace Illuminate\\Support;
/** @template TValue */
class Collection {
    public function sum($k) {}
    /** @return static */
    public function filter() {}
    /** @return TValue|null */
    public function last() {}
    /** @return static */
    public function map($c) {}
    /** @return static */
    public function keys() {}
}
class Carbon {
    public function addDay(): static {}
    /** @return mixed|\\Illuminate\\Support\\Carbon */
    public function get($k) {}
}
namespace Illuminate\\Database\\Eloquent;
/** @mixin \\Illuminate\\Database\\Query\\Builder */
class Builder {
    /** @return $this */
    public function where($c) { return $this; }
    /** @return \\Illuminate\\Database\\Eloquent\\Collection|static[] */
    public function get() {}
    /** @return \\Illuminate\\Database\\Eloquent\\Model|static|null */
    public function first() {}
    public function find($id) {}
    public function __call($m, $a) {}
}
class Collection extends \\Illuminate\\Support\\Collection {}
abstract class Model {
    /** @return \\Illuminate\\Database\\Eloquent\\Builder */
    public static function query() {}
    /** @return \\Illuminate\\Database\\Eloquent\\Collection<int, static> */
    public static function all() {}
    public function save() {}
    /** @return \\Illuminate\\Database\\Eloquent\\Relations\\HasMany */
    public function hasMany($related) {}
    public function belongsTo($related) {}
    public function __call($m, $a) {}
    public static function __callStatic($m, $a) {}
}
namespace Illuminate\\Database\\Eloquent\\Relations;
abstract class Relation { public function getResults() {} }
class HasMany extends Relation { public function create(array $a) {} }
class BelongsTo extends Relation { public function associate($m) {} }
namespace Illuminate\\Database\\Query;
class JoinClause extends Builder { public function on($a) {} }
namespace Illuminate\\Database\\Eloquent;
trait SoftDeletes { public function restore() {} }
class SoftDeletingScope { protected function addWithTrashed($builder) {} }
''',
    # Closure parameters and SoftDeletes macros.
    'app/Models/Search.php': '''<?php
namespace App\\Models;

use Illuminate\\Database\\Eloquent\\Builder;
use Illuminate\\Database\\Eloquent\\Model;
use Illuminate\\Database\\Eloquent\\SoftDeletes;
use Illuminate\\Database\\Eloquent\\Relations\\HasMany;

class Order extends Model {
    use SoftDeletes;
    public function items(): HasMany { return $this->hasMany(Item::class); }
    public function scopePaid($q) { return $q; }
    public function scopeRecent(Builder $query) {
        $query->paid();
        $query->where(function ($q) { $q->paid(); });
    }
    public function scopeStale($query) { return $query->paid(); }
}
class Item extends Model {
    public function tags(): HasMany { return $this->hasMany(Tag::class); }
    public function scopeCheap($q) { return $q; }
}
class Tag extends Model { public function scopeHot($q) { return $q; } }
class Search {
    public function run(User $user) {
        Post::where(function ($q) { $q->published(); });
        Order::whereHas('items', fn ($q) => $q->cheap());
        Order::with(['items.tags' => function ($q) { $q->hot(); }, 'items']);
        $user->posts()->when(true, function ($q) { $q->published(); });
        Post::query()->join('t', function ($join) { $join->on('a'); });
        Post::query()->whereIn('id', function ($q) { $q->select('id'); });
        Post::where(function (Builder $q) { $q->where('x'); });
        Order::withTrashed()->paid();
        Post::withTrashed();
        $x->whereHas('items', fn ($q) => $q->cheap());
    }
    public function scopeOdd(Builder $b) { $b->where('x'); }
}
''',
    # Collections of models: foreach and closure parameters get the element.
    'app/Models/Shelf.php': '''<?php
namespace App\\Models;

use Illuminate\\Database\\Eloquent\\Model;

class Book extends Model { public function read() {} }
class Shelf extends Model {
    public function books() { return $this->hasMany(Book::class); }
    public function run() {
        foreach ($this->books as $book) { $book->read(); }
        foreach (Book::where('x')->get() as $i => &$b) { $b->read(); }
        foreach (Book::all() as $b2) { $b2->read(); }
        $this->books->each(fn ($b3) => $b3->read());
        $this->books()->each(function ($b4) { $b4->read(); });
        Book::chunk(10, function ($rows) { foreach ($rows as $r) { $r->read(); } });
        $this->books->filter()->last()->read();
        $this->books->map(fn ($x) => $x)->last()->read();
        foreach ($this->books->keys() as $k) { $k->read(); }
        foreach ($unknown as $u) { $u->read(); }
        /** @var Book $z */
        $n = 1;
        foreach ($unknown as $z) { $z->read(); }
        $d = new Book();
        foreach ($unknown as $d) {}
        $d->read();
    }
}
''',
    'app/Events/OrderPlaced.php': '''<?php
namespace App\\Events;

use Illuminate\\Foundation\\Events\\Dispatchable;

class OrderPlaced { use Dispatchable; public function __construct($order) {} }
class Shipped {}
''',
    'app/Listeners/SendReceipt.php': '''<?php
namespace App\\Listeners;

use App\\Events\\OrderPlaced;
use App\\Events\\Shipped;

class SendReceipt {
    public function handle(OrderPlaced $e) {}
    public function handleShipped(Shipped $e) {}
    protected function handleHidden(Shipped $e) {}
}
class Audit { public function __invoke() {} public function shipped() {} }
''',
    'app/Providers/EventServiceProvider.php': '''<?php
namespace App\\Providers;

use App\\Events\\OrderPlaced;
use App\\Listeners\\Audit;
use App\\Listeners\\SendReceipt;
use App\\Policies\\PostPolicy;
use Illuminate\\Support\\Facades\\Event;
use Illuminate\\Support\\Facades\\Gate;

class EventServiceProvider {
    protected $listen = [OrderPlaced::class => [SendReceipt::class, Audit::class]];
    protected $policies = [\\App\\Models\\Feed::class => PostPolicy::class];
    public function boot() {
        Event::listen('App\\Events\\Shipped', [Audit::class, 'shipped']);
        Gate::define('admin', [PostPolicy::class, 'admin']);
        Gate::define('closure', fn () => true);
    }
}
''',
    'app/Jobs/ProcessOrder.php': '''<?php
namespace App\\Jobs;

use Illuminate\\Foundation\\Bus\\Dispatchable;

class ProcessOrder { use Dispatchable; public function handle() {} }
''',
    'app/Policies/PostPolicy.php': '''<?php
namespace App\\Policies;

class PostPolicy {
    public function update($u, $p) {}
    public function editPost($u, $p) {}
    public function create($u) {}
    public function admin($u) {}
}
''',
    'app/Http/Controllers/ShopController.php': '''<?php
namespace App\\Http\\Controllers;

use App\\Events\\OrderPlaced;
use App\\Events\\Shipped;
use App\\Jobs\\ProcessOrder;
use App\\Models\\Feed;
use App\\Models\\Post;
use App\\Models\\User;
use Illuminate\\Support\\Facades\\Bus;
use Illuminate\\Support\\Facades\\Gate;

class ShopController {
    public function store(Post $post, User $user, Feed $feed) {
        event(new OrderPlaced(1));
        OrderPlaced::dispatch(1);
        event(new Shipped());
        ProcessOrder::dispatch();
        dispatch(new ProcessOrder());
        Bus::dispatchSync(new ProcessOrder());
        $this->authorize('update', $post);
        $user->can('edit-post', $post);
        Gate::allows('create', Post::class);
        $user->can('update', $feed);
        Gate::allows('admin');
        $user->can('missing', $post);
        redirect()->with('x', 1);
        $this->dispatch('refresh');
    }
}
''',
    'app/Models/Feed.php': '''<?php
namespace App\\Models;

use Illuminate\\Database\\Eloquent\\Model;
use Illuminate\\Database\\Eloquent\\Casts\\Attribute;
use Illuminate\\Database\\Eloquent\\Relations\\HasMany;

class User extends Model {
    public function posts(): HasMany { return $this->hasMany(Post::class)->where('x'); }
    public function getFullNameAttribute() { return ''; }
    public function setFullNameAttribute($v) {}
    protected function nickName(): Attribute { return Attribute::make(get: fn () => ''); }
    public function email() { return ''; }
    public function scopeActive($q) { return $q; }
}
class Post extends Model {
    public function author() { return $this->belongsTo(User::class); }
    public function scopePublished($q) { return $q; }
    public function publish() {}
}
class Svc { public static function make(): Svc { return new static(); } }
class SubSvc extends Svc { public function only() {} }
class Feed {
    public function run(User $user) {
        SubSvc::make()->only();
        Post::where('a')->published()->get();
        Post::published();
        Post::query()->select('x')->published();
        $user->posts()->create([]);
        $user->posts()->published();
        $user->posts->sum('x');
        Post::first()->publish();
        Post::find(1)->author->posts();
        $q = Post::where('b');
        $q->published();
        (new Post)->publish();
        Post::nothing();
        $user->posts()->get()->filter()->sum('y');
        now()->addDay()->addDay();
        now()->get('k')->addDay();
        $x->foo()->bar();
        $user->save();
        $user->hasMany(Post::class)->active();
        $user->posts->last()->publish();
    }
    public function relations(User $user, Post $post) {
        $n = $user->posts;
        echo $post->author->email;
        $user->posts = [];
        $post?->author;
        return $user->name;
    }
    public function accessors(User $user, Post $post) {
        echo $user->full_name;
        $user->full_name = 'x';
        echo $user->nick_name;
        $user->nick_name = 'y';
        echo $user->fullName;
        echo $user->email;
        $post->title = $user->posts;
    }
    public function names(User $user) {
        Post::with('author.posts')->get();
        User::whereHas('posts', fn ($q) => $q->has('author'))->get();
        $user->load(['posts:id' => fn ($q) => $q, 'missing']);
        $user->posts->load('author');
        User::withCount('posts as n')->get();
        redirect('/x')->with('posts', 1);
        $user->posts->has('author');
    }
    public function helpers() {
        redirect()->route('home');
        redirect(null)->route('back');
        redirect('/x')->with('k', 1);
        redirect(to: '/x')->with('k', 2);
        $r = redirect();
        $r->intended('/');
        session()->put('a', 1);
        session('k')->forget('a');
        auth()->guard('web');
        auth('web')->user();
        auth()->user();
    }
}
''',
    # Laravel auth: config/auth.php names each guard's user model.
    'vendor/laravel/framework/src/Illuminate/auth.php': '''<?php
namespace Illuminate\\Contracts\\Auth;
interface StatefulGuard extends Guard { public function logout(); }

namespace Illuminate\\Http;
class Request {
    /** @return mixed */
    public function user($guard = null) {}
}

namespace Illuminate\\Support\\Facades;
class Auth extends Facade {
    protected static function getFacadeAccessor() { return 'auth'; }
}
''',
    'config/auth.php': '''<?php
use App\\Models\\User;
return [
    'defaults' => ['guard' => env('AUTH_GUARD', 'web')],
    'guards' => [
        'web' => ['driver' => 'session', 'provider' => 'users'],
        'admin' => ['driver' => 'session', 'provider' => 'admins'],
        'legacy' => ['driver' => 'session', 'provider' => 'db'],
        'ghost' => ['driver' => 'session', 'provider' => 'ghosts'],
    ],
    'providers' => [
        'users' => ['driver' => 'eloquent', 'model' => env('AUTH_MODEL', User::class)],
        'admins' => ['driver' => 'eloquent', 'model' => 'App\\\\Models\\\\Admin'],
        'ghosts' => ['driver' => 'eloquent', 'model' => App\\Models\\Ghost::class],
        'db' => ['driver' => 'database', 'table' => 'users'],
    ],
];
''',
    'app/Http/Account.php': '''<?php
namespace App\\Http;

use Illuminate\\Http\\Request;
use Illuminate\\Support\\Facades\\Auth;

class Admin extends \\Illuminate\\Database\\Eloquent\\Model {}
class Account {
    public function show(Request $request, $g) {
        $request->user()->posts();
        $request->user(null)->posts();
        auth()->user()->posts();
        Auth::user()->posts();
        $u = $request->user();
        $u->posts();
        $request->user('admin')->audit();
        auth('admin')->user()->audit();
        Auth::guard('admin')->user()->audit();
        Auth::guard()->logout();
        $request->user($g)->posts();
        auth()->guard($g)->user()->posts();
        $request->user('legacy')->posts();
        $request->user('ghost')->posts();
    }
}
''',
    'app/Models/Admin.php': '''<?php
namespace App\\Models;
class Admin extends \\Illuminate\\Database\\Eloquent\\Model { public function audit() {} }
''',
    'vendor/lx/LxServiceProvider.php': '''<?php
namespace Lx;
class LxServiceProvider extends \\Illuminate\\Support\\ServiceProvider {
    public function register() {
        $this->app->singleton(PaymentGateway::class, FakeGateway::class);
        $this->app->singleton('report', Report::class);
        $this->app->singleton('report', Thing::class);
        $this->app->singleton('cache', fn ($app) => new Thing());
    }
}
''',
    'lx.php': '''<?php
namespace Lx;
class LogManager { public function error($m) {} }
class Dispatcher { public function listen($e) {} }
class Mailer { public function send() {} }
interface PaymentGateway { public function charge(); }
class StripeGateway implements PaymentGateway { public function charge() {} }
class FakeGateway implements PaymentGateway { public function charge() {} }
interface Clock { public function now(); }
class SystemClock implements Clock { public function now() {} }
class Report { public function build() {} }
class Thing { public function go() {} }
class CacheManager { public function get($k) {} }
class CacheFacade extends \\Illuminate\\Support\\Facades\\Facade {
    protected static function getFacadeAccessor() { return 'cache'; }
}
''',
    'app/Providers/AppServiceProvider.php': '''<?php
namespace App\\Providers;

use Illuminate\\Support\\ServiceProvider;
use Lx\\PaymentGateway;
use Lx\\StripeGateway;
use Lx\\Clock;
use Lx\\SystemClock;
use Lx\\CacheManager;

class AppServiceProvider extends ServiceProvider {
    public function register() {
        $this->app->singleton(PaymentGateway::class, StripeGateway::class);
        $this->app->bind(Clock::class, fn ($app) => new SystemClock());
        $this->app->singleton('cache', function ($app) { return new CacheManager($app); });
        $this->app->bind('mailer.custom', \\Lx\\Mailer::class);
        $q->bind(':id', $id);
        $this->app->alias(\\Lx\\Report::class, 'reports');
        $this->app->alias('image', \\Lx\\Image::class);
    }
    public function boot() {
        $this->app->make(PaymentGateway::class)->charge();
        $this->app['events']->listen('booted');
    }
}
''',
    'app/Http/Shop.php': '''<?php
namespace App\\Http;

use Lx\\Clock;
use Lx\\PaymentGateway;
use Lx\\CacheFacade;
use Illuminate\\Support\\Facades\\App;

class Shop {
    public function buy() {
        app('log')->error('x');
        app(PaymentGateway::class)->charge();
        resolve(Clock::class)->now();
        app()->runningInConsole();
        app()->make('mailer.custom')->send();
        App::make(Clock::class)->now();
        app('report')->build();
        app('nope')->go();
        $events = app('events');
        $events->listen('y');
        CacheFacade::get('k');
        app('Lx\\\\Thing')->go();
        app(\\Psr\\Log\\LoggerInterface::class)->error('z');
        Cache::nothing();
    }
}
''',
    'promise.php': '''<?php
namespace Promise;
function resolve($value) {}
class Chain {
    public function run() { resolve(\\Lx\\Clock::class)->now(); }
}
''',
    'config/app.php': '''<?php
return [
    'name' => env('APP_NAME'),
    'aliases' => \\Illuminate\\Support\\Facades\\Facade::defaultAliases()->merge([
        'Shop' => App\\Http\\Shop::class,
    ])->toArray(),
];
''',
    'magic.php': '''<?php
namespace Mx;

/**
 * @method $this addDays(int $value = 1) Add days.
 * @method static void flush()
 * @method Clock|Moment pick()
 */
interface DateLike {}

interface Moment extends DateLike {
    public function copy(): static;
}

/**
 * @method Moment endOfDay()
 * @method void real()
 * @method static Clock fromFormat(string $f)
 */
class Clock implements Moment {
    public function __call($m, $a) {}
    public function copy(): static { return $this; }
    public function real(): void {}
}

function moment(): Moment { return new Clock(); }

class Calendar {
    public function run(Clock $c) {
        moment()->addDays(3)->copy();
        $c->endOfDay()->addDays(2);
        $c->real();
        Clock::fromFormat('Y')->real();
        moment()->pick()->copy();
        $c->nope();
    }
}
''',
    # Interfaces, PHP built-in ancestors and dynamic wheres.
    'builtin.php': '''<?php
namespace Bx;

use App\\Models\\Order;

/** @method void tagged() */
interface Shape { public function area(): float; }
abstract class Base implements Shape {}

interface Stamp extends \\DateTimeInterface, \\JsonSerializable {}
class Stamped extends \\DateTime implements Stamp {
    public function __call($m, $a) {}
    public function jsonSerialize(): mixed { return 1; }
}
class Oops extends \\RuntimeException {}
class Thing extends \\Some\\Vendor\\Base {}
interface Fields extends \\Some\\Vendor\\Fields {}

function stamp(): Stamped { return new Stamped(); }
function fields(): Fields {}

class Client {
    public function run(Base $b, Oops $e, Thing $t) {
        $b->area();
        $b->tagged();
        stamp()->modify('+1 day')->format('Y');
        stamp()->unknownMagic();
        $e->getMessage();
        $t->anything();
        Order::whereStatus('x')->paid();
        fields()->getVersion();
    }
    public function guard() {
        try {} catch (Oops $e) { $e->getMessage(); }
        catch (\\LogicException | \\Error $x) { $x->getTrace(); }
    }
}
''',
    'src/Ix/Infer.php': '''<?php
namespace Ix;
class Repo {
    /** @var Item */
    protected $item;
    public function make() { return new Item(); }
    public function maybe($x) { if ($x) { return null; } return $this->make(); }
    public function me() { return $this; }
    public function mixed($x) { if ($x) { return new Item(); } return new Other(); }
    public function arr() { return []; }
    public function loopA() { return $this->loopB(); }
    public function loopB() { return $this->loopA(); }
    public function viaVar() { $i = new Item(); return $i; }
    public function getter() { return $this->item; }
    public function nested() { $f = function () { return new Other(); }; return new Item(); }
}
class Item { public function save() {} }
class Other { public function save() {} }
function build() { return new Item(); }
class Client {
    public function run(Repo $r) {
        $r->make()->save();
        $r->maybe(1)->save();
        $r->me()->make()->save();
        $r->mixed(1)->save();
        $r->arr()->save();
        $r->loopA()->save();
        $r->viaVar()->save();
        $r->getter()->save();
        $r->nested()->save();
        build()->save();
    }
}
''',
    # Eloquent attribute casts.
    'app/Models/Casts.php': '''<?php
namespace App\\Models;

use Illuminate\\Database\\Eloquent\\Model;
use Illuminate\\Database\\Eloquent\\SoftDeletes;
use Illuminate\\Database\\Eloquent\\Casts\\AsCollection;

enum Status: string { public function label() {} }
class Money { public function format() {} }
class MoneyCast { public function get($m, $k, $v, $a): Money {} }
class Plain {}
class Event extends Model {
    use SoftDeletes;
    protected $dates = ['starts_at'];
    protected $casts = [
        'status' => Status::class, 'price' => MoneyCast::class, 'meta' => 'array',
        'tags' => AsCollection::class, 'opens_at' => 'immutable_datetime:H:i', 'raw' => Plain::class,
    ];
    protected function casts(): array { return array_merge(parent::casts(), ['ends_at' => 'date']); }
    public function meta() { return $this->hasMany(Item::class); }
}
class Draft extends Event { public $timestamps = false; protected $casts = ['status' => 'string']; }
class Note { protected $casts = ['seen_at' => 'datetime']; public $seen_at; }
class Calendar {
    public function run(Event $e, Draft $d, Note $n) {
        $e->starts_at->addDay();
        $e->ends_at->addDay();
        $e->opens_at->addDay();
        $e->created_at?->addDay();
        $e->deleted_at->addDay();
        $e->status->label();
        $e->price->format();
        $e->tags->sum('x');
        $e->meta->sum('x');
        $e->raw->x();
        $d->created_at->addDay();
        $d->starts_at->addDay();
        $d->status->label();
        $n->seen_at->addDay();
    }
}
''',
    'src/Tp/Crud.php': '''<?php
namespace Tp;

class BaseRepo { public function find($id) { return $id; } }
class ARepo extends BaseRepo { public function only() {} }
class BRepo extends BaseRepo { public function only() {} }

trait Crud {
    public function show($id) {
        $this->repo->find($id);
        $this->repo->only();
        $this->repo->nowhere();
    }
}
trait Nested { use Crud; }
class CtrlA { use Crud; private ARepo $repo; }
class CtrlB { use Nested; public function __construct(private BRepo $repo) {} }

trait Listing { public function index() { $this->repo->find(1); } }
abstract class BaseCtrl { use Listing; }
class ChildCtrl extends BaseCtrl { protected ARepo $repo; }

trait Loose { public function index() { $this->repo->find(1); } }
class TypedUser { use Loose; private ARepo $repo; }
class UntypedUser { use Loose; private $repo; }

class CRepo extends BaseRepo { public function find($id) { return 1; } }
trait Override { public function index() { $this->repo->find(1); } }
class OverA { use Override; private ARepo $repo; }
class OverC { use Override; private CRepo $repo; }
class OverGone { use Override; private GoneRepo $repo; }
''',
    # Docblock element types: `@param`, `@return` and `@var` arrays/collections.
    'src/El/Elements.php': '''<?php
namespace El;

use Illuminate\\Support\\Collection;

class Item { public function go() {} }
class Other { public function go() {} }
class Box {
    /** @return Item[] */
    public function items() { return []; }
    /** @return Collection|Item[] */
    public function coll() {}
    /** @return Collection<int, Item> */
    public function generic() {}
    /** @return Other|Item[] */
    public function either() {}
    /** @return \\stdClass[] */
    public function rows() { return []; }
    /** @return string[] */
    public function names() { return []; }
    /**
     * @param Item[] $list
     * @param Collection<int, Item> $c
     * @param Item $one
     * @param Item|Other $amb
     */
    public function run(array $list, Collection $c, $one, $amb, $two) {
        foreach ($list as $a) { $a->go(); }
        foreach ($c as $b) { $b->go(); }
        $c->first()->go();
        $one->go();
        $amb->go();
        $list->go();
        foreach ($this->items() as $d) { $d->go(); }
        $this->coll()->first()->go();
        foreach ($this->generic() as $e) { $e->go(); }
        foreach ($this->either() as $f) { $f->go(); }
        foreach ($this->rows() as $g) { $g->go(); }
        foreach ($this->names() as $h) { $h->go(); }
        $this->items()->go();
        /** @var Item[] $rows */
        $rows = $this->load();
        foreach ($rows as $r) { $r->go(); }
        /** @var Item[] $o */
        $o = $this->other();
        $o->go();
        /** @var Collection<int, Other> $more */
        foreach ($more as $m) { $m->go(); }
    }
    /** @param Item $x */
    public function reassigned($x) {
        $x = new Other();
        $x->go();
    }
    /** @return array */
    public function load() {}
    /** @return Other */
    public function other() {}
}
''',
    # Element types on properties: `@var Foo[]`, `Collection<int, Foo>`, promoted `@param`.
    'src/El/Props.php': '''<?php
namespace El;

use Illuminate\\Support\\Collection;

class Holder {
    /** @var Item[] */
    private $items = [];
    /** @var Collection<int, Item> */
    private Collection $coll;
    /** @var array<string, Other> */
    protected array $others = [];
    /** @var Item[] */
    private $plain;
    /** @var Other|Item[] */
    private $either;
    /** @param Collection<int, Other> $promoted */
    public function __construct(private Collection $promoted) {}
    public function run() {
        foreach ($this->items as $a) { $a->go(); }
        $this->coll->first()->go();
        foreach ($this->others as $b) { $b->go(); }
        foreach ($this->promoted as $c) { $c->go(); }
        $this->coll->each(fn ($d) => $d->go());
        $this->plain->go();
        $this->either->go();
    }
}
class Sub extends Holder {
    public function more() { foreach ($this->others as $e) { $e->go(); } }
}
''',
    # Conditional returns on methods and boolean-template defaults.
    'src/Cr/Cond.php': '''<?php
namespace Cr;

class Upload extends \\SplFileInfo { public function store() {} }
class Bag { public function all() {} }
class Resp { public function json() {} }
class Promise { public function wait() {} }
/** @template TAsync of bool = false */
class Pending {
    /**
     * @return Resp|Promise
     * @phpstan-return (TAsync is false ? Resp : Promise)
     */
    public function post($url) {}
    /** @return Resp|Promise */
    public function put($url) {}
}
class Req {
    /** @return ($key is null ? Bag : Upload|Upload[]|null) */
    public function file($key = null) {}
    /** @return ($key is null ? Bag : mixed) */
    public function query($key = null) { return new Bag(); }
    public function run(Pending $p, $k) {
        $this->file('a')->store();
        $this->file()->all();
        $this->file(null)->all();
        $this->file($k)->store();
        $this->query()->all();
        $this->query('a')->all();
        $p->post('u')->json();
        $p->put('u')->json();
        $f = $this->file('b');
        $f->store();
        $f->getSize();
    }
}
''',
    # Templates stand for the class their `of` bound names.
    'src/Tb/Bound.php': '''<?php
namespace Tb;

use Tb\\Base as Model;

class Base { public function go() {} }
class Token extends Base { public function revoke() {} }
/**
 * @template TRelated of Model
 * @template TValue
 * @template TToken of Model = Token
 */
class Rel {
    /** @var TToken */
    protected $token;
    /** @var TRelated */
    protected $related;
    /** @var TValue */
    protected $value;
    /**
     * @template TOwn
     * @var TOwn
     */
    protected $own;
    /** @return TRelated */
    public function getRelated() {}
    public function run() {
        $this->related->go();
        $this->value->go();
        $this->getRelated()->go();
        $this->token->revoke();
    }
    /**
     * @template T of \\Tb\\Base
     * @param T $m
     */
    public function take($m) { $m->go(); }
}
''',
    'routes/web.php': '''<?php
App::make(\\Lx\\Clock::class)->now();
Cache::get('r');
Shop::buy();
''',
    'app/Providers/RouteServiceProvider.php': '''<?php
namespace App\\Providers;
use Illuminate\\Support\\Facades\\Route;
class RouteServiceProvider {
    // protected $namespace = 'Wrong\\\\Ns';
    protected $namespace = 'Rt\\\\Http';
    public function boot() {
        $this->routes(function () {
            Route::middleware('api')->prefix('api')->namespace($this->namespace)
                ->group(base_path('routes/api.php'));
        });
    }
}
''',
    'routes/api.php': '''<?php
use Rt\\Http\\PhotoController;
use Rt\\Http\\Admin\\PanelController as Panel;
Route::get('/legacy', 'LegacyController@show')->name('legacy')->middleware('auth');
Route::post('/inh', 'LegacyController@rtInherited');
Route::apiResource('photos', PhotoController::class)->only(['index', 'show']);
Route::resource('user-categories', Panel::class)->except(['create', 'store', 'destroy']);
Route::match(['get', 'post'], 'both', [Panel::class, 'rtBoth']);
Route::view('/welcome', 'welcome');
Route::get('/fn', function () { return 1; });
Route::get('/invoke', Panel::class);
Route::prefix('admin')->name('admin.')->controller(Panel::class)->group(function () {
    include __DIR__ . '/crud.php';
});
Route::group(['prefix' => 'old', 'namespace' => 'Admin', 'as' => 'old.'], function () {
    Route::get('panel', ['uses' => 'PanelController@rtLegacy', 'as' => 'panel']);
});
Route::apiResource('order-statuses', \\Rt\\Http\\LegacyController::class)->only('show');
''',
    'routes/crud.php': '''<?php
Route::get('/list', 'rtList')->name('list');
''',
    'rt_controllers.php': '''<?php
namespace Rt\\Http;
class RtBaseController { public function rtInherited() {} }
class LegacyController extends RtBaseController { public function show() {} }
class PhotoController { public function index() {} public function show() {} }
namespace Rt\\Http\\Admin;
class PanelController {
    public function __invoke() {}
    public function rtBoth() {}
    public function rtList() {}
    public function rtLegacy() {}
    public function update() {}
}
''',
    'app/Http/RtLinks.php': '''<?php
namespace Rt\\Http;
use Illuminate\\Support\\Facades\\Redirect;
use Illuminate\\Support\\Facades\\URL;
class RtLinks {
    public function go($request, $x) {
        route('legacy', ['id' => 1]);
        to_route('old.panel');
        Redirect::route('admin.list');
        redirect()->route('user-categories.update', 3);
        URL::signedRoute('photos.show');
        route('rt.nope');
        $request->route('post');
        route($x);
    }
}
''',
    # --- view variables typed from the code rendering the view ---
    'app/Http/VvController.php': '''<?php
namespace Vv;
use Illuminate\\Support\\Facades\\View;
class Post {
    public function title() {}
    public function author(): Author {}
    /** @return Post[] */
    public function siblings(): array {}
}
class Author { public function name() {} }
class Other { public function title() {} }
class PostController {
    public function show(Post $post) { return view('vv.show', compact('post')); }
    public function edit(Post $post) {
        return view('vv.show')->with('post', $post)->withAuthor($post->author());
    }
    public function a(Other $o) { return View::make('vv.mixed', ['item' => $o]); }
    public function b(Post $p) { return view('vv.mixed', ['item' => $p]); }
    public function c(Post $p, $data) { return view('vv.opaque', $data); }
}
class WishComposer {
    public function compose(\\Illuminate\\View\\View $view) { $view->with('wish', new Author); }
}
class VvProvider {
    public function boot() {
        View::composer(['vv.comp*'], WishComposer::class);
        View::share('shared', new Post);
    }
}
''',
    'resources/views/vv/composed.blade.php': '''{{ $wish->name() }}
{{ $shared->title() }}
''',
    'resources/views/vv/show.blade.php': '''{{ $post->title() }}
{{ $author->name() }}
@include('vv.partial')
@include('vv.partial2', ['p' => $post->author()])
@each('vv.row', $post->siblings(), 'row')
@foreach ($post->siblings() as $sib)
    @include('vv.sib')
@endforeach
{{ $nobody->title() }}
''',
    'resources/views/vv/partial.blade.php': '''{{ $post->author()->name() }}
''',
    'resources/views/vv/partial2.blade.php': '''{{ $p->name() }}
''',
    'resources/views/vv/row.blade.php': '''{{ $row->title() }}
''',
    'resources/views/vv/sib.blade.php': '''{{ $sib->title() }}
''',
    'resources/views/vv/mixed.blade.php': '''{{ $item->title() }}
''',
    'resources/views/vv/opaque.blade.php': '''{{ $p->title() }}
''',
    # --- `a ?? b`, `a ?: b`, `c ? a : b` receivers; lines pinned below ---
    'app/Either.php': '''<?php
namespace Ee;
class Post { public function title() {} }
class Other { public function title() {} }
class Repo { public function find(): ?Post {} }
class EeUse {
    public function a(Repo $r, ?Post $p, $flag) {
        ($p ?? $r->find())->title();
        $x = $p ?: new Post; $x->title();
        $y = $p ?? null; $y->title();
        $z = $flag ? new Post : new Other; $z->title();
        $w = $p ?? $unknown; $w->title();
        $v = $flag ? [] : $r->find(); $v->title();
        $u = new Post; $u = $flag ? $r : $p; $u->title();
    }
    private function gen(): \\Generator { yield 1; }
    public function b($deep) {
        /** @var Post[] $rows */
        $rows = $deep ? $this->gen() : $this->gen();
        foreach ($rows as $row) { $row->title(); }
    }
}
''',
    # --- Livewire components, mounts and wire: actions ---
    'app/Http/Livewire/Cart/CartPanel.php': '''<?php
namespace App\\Http\\Livewire\\Cart;
use Livewire\\Component;
use App\\Models\\LwItem;
class CartPanel extends Component {
    public LwItem $item;
    public $qty = 1;
    private LwItem $hidden;
    public function mount(LwItem $item) { $this->item = $item; }
    public function add($id) {}
    public function remove() {}
    public function total() {}
}
''',
    'app/Http/Livewire/LabelList.php': '''<?php
namespace App\\Http\\Livewire;
use Livewire\\Component;
class LabelList extends Component {
    public function render() { return view('livewire.tags.list'); }
    public function delete($id) {}
}
''',
    'app/Models/LwItem.php': '''<?php
namespace App\\Models;
class LwItem { public function label() {} }
''',
    'resources/views/livewire/cart/cart-panel.blade.php': '''<div>
<button wire:click="add({{ $item->label() }})">+</button>
<button wire:click.prevent="remove" wire:loading.attr="disabled">-</button>
<input wire:model="qty" type="text">
<x-button class="b"
    wire:click="total" />
<span wire:click="$refresh">{{ $this->total() }}</span>
@include('livewire.cart.part')
{{ $hidden->label() }}
</div>
''',
    'resources/views/livewire/cart/part.blade.php': '''{{ $item->label() }}
<a wire:click="remove">x</a>
''',
    'resources/views/livewire/tags/list.blade.php': '''<a wire:click="delete(1)">d</a>
''',
    'resources/views/lwpage.blade.php': '''<livewire:cart.cart-panel :item="$x" />
@livewire('label-list')
<livewire:styles/>
<livewire:missing.thing />
<button wire:click="orphan">o</button>
''',
    'l11/bootstrap/app.php': '''<?php
return Application::configure(basePath: dirname(__DIR__))
    ->withRouting(web: __DIR__ . '/../routes/web.php', api: __DIR__ . '/../routes/api.php',
                  apiPrefix: 'v2');
''',
    'l11/routes/api.php': '''<?php
Route::get('ping', [\\Rt\\Http\\PhotoController::class, 'index']);
''',
    'l11/routes/web.php': '''<?php
Route::get('/', [\\Rt\\Http\\PhotoController::class, 'index']);
''',
    # --- Blade views; line numbers in home.blade.php are pinned below ---
    'resources/views/pages/home.blade.php': '''@extends('layouts.app')
@inject('stats', 'App\\Services\\Stats')
@section('title', $stats->title())
@foreach ($stats->posts() as $post)
    <h2>{{ $post->headline() }}</h2>
    @include('partials.card', ['post' => $post])
@endforeach
@includeFirst(['partials.missing', 'partials.card'])
{{-- {{ $stats->hidden() }} --}}
<div>@{{ vue.call() }} mail me: user@example.com</div>
@verbatim {{ $stats->verbatim() }} @endverbatim
<style>@media (max-width: 600px) { a { color: red } }</style>
<x-alert :level="$stats->level()" class="{{ $stats->css() }}" />
<x-button>Go</x-button>
<x-forms.input />
<x-ui::card />
<x-pkg::badge />
<x-unknown::thing />
{{ $errors->first('email') }}
{!!
    $stats->total() !!}
@php
    /** @var \\App\\Services\\Stats $other */
    $other->total();
@endphp
@if ($stats->ready())
@endif
<x-slot:footer>{{ $stats->footer() }}</x-slot>
<x-fancy />
''',
    'resources/views/layouts/app.blade.php': '''<html><body>@yield('content')</body></html>
<a href="{{ route('admin.list') }}">list</a>
''',
    'resources/views/partials/card.blade.php': '''<div class="card">static</div>
''',
    'resources/views/components/button.blade.php': '''<button>{{ $slot }}</button>
''',
    'resources/views/components/forms/input/index.blade.php': '''<input>
''',
    'resources/views/ui/card.blade.php': '''<div></div>
''',
    'resources/views/welcome.blade.php': '''<h1>Welcome</h1>
''',
    # `@can` family: the policy method for a typed model, else the Gate::define ability.
    'resources/views/can.blade.php': '''@inject('feed', 'App\\Models\\Feed')
@can('update', $feed) a @elsecan('admin') b @endcan
@cannot('edit-post', $feed) c @endcannot
@canany(['update', 'create'], \\App\\Models\\Feed::class) d @endcanany
@can('missing', $feed) e @endcan
<p>@can only text</p>
''',
    'vendor/acme/pkg/resources/views/components/badge.blade.php': '''<span></span>
''',
    'vendor/acme/pkg/resources/views/mail/order.blade.php': '''<p></p>
''',
    'vendor/acme/pkg/src/PkgServiceProvider.php': '''<?php
namespace Acme\\Pkg;
class PkgServiceProvider {
    public function boot() { $this->loadViewsFrom(__DIR__ . '/../resources/views', 'pkg'); }
}
''',
    'app/Providers/ViewServiceProvider.php': '''<?php
namespace App\\Providers;
use Illuminate\\Support\\Facades\\Blade;
class ViewServiceProvider {
    public function boot() {
        Blade::anonymousComponentPath(resource_path('views/ui'), 'ui');
        Blade::component('fancy', \\App\\View\\Components\\Alert::class);
    }
}
''',
    'app/View/Components/Alert.php': '''<?php
namespace App\\View\\Components;
class Alert { public function __construct($level = null) {} public function render() {} }
''',
    'app/Services/Stats.php': '''<?php
namespace App\\Services;
use App\\Models\\BlPost;
class Stats {
    public function title() {}
    /** @return BlPost[] */
    public function posts(): array { return []; }
    public function hidden() {}
    public function verbatim() {}
    public function level() {}
    public function css() {}
    public function total() {}
    public function ready() {}
    public function footer() {}
}
''',
    'app/Models/BlPost.php': '''<?php
namespace App\\Models;
class BlPost { public function headline() {} }
''',
    'app/Http/Controllers/HomeController.php': '''<?php
namespace App\\Http\\Controllers;
use Illuminate\\Support\\Facades\\View;
class HomeController {
    public function index() { return view('pages.home', ['x' => 1]); }
    public function missing() { return View::make('pages.missing'); }
    public function mail() { return $this->view('pkg::mail.order'); }
}
''',
}

# (description, assertion) pairs evaluated against the freshly built index.
SELFTEST_CHECKS: List[Tuple[str, str, Any]] = [
    # --- symbol extraction ---
    ("class symbol", "SELECT count(*) FROM symbols WHERE fqn='App\\Widget' AND type='class'", 1),
    ("interface symbol", "SELECT count(*) FROM symbols WHERE fqn='App\\Renderable' AND type='interface'", 1),
    ("trait symbol", "SELECT count(*) FROM symbols WHERE fqn='App\\Loggable' AND type='trait'", 1),
    ("enum symbol typed as enum", "SELECT count(*) FROM symbols WHERE fqn='App\\Suit' AND type='enum'", 1),
    ("enum method indexed", "SELECT count(*) FROM symbols WHERE fqn='App\\Suit::label'", 1),
    ("enum cases indexed", "SELECT count(*) FROM symbols WHERE type='enum_case'", 2),
    ("class constant indexed", "SELECT count(*) FROM symbols WHERE fqn='App\\Widget::KIND' AND type='constant'", 1),
    ("property indexed", "SELECT count(*) FROM symbols WHERE fqn='App\\Widget::$label' AND type='property'", 1),
    ("static property indexed", "SELECT count(*) FROM symbols WHERE fqn='App\\Widget::$count' AND is_static=1", 1),
    ("return type recorded, qualified", "SELECT return_type FROM symbols WHERE fqn='App\\Factory::make'",
     '\\App\\Widget'),
    ("file symbol for procedural entry",
     "SELECT count(*) FROM symbols WHERE fqn='file:entry.php' AND type='file'", 1),

    # --- relationships ---
    ("implements resolved",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Widget' AND edge_type='IMPLEMENTS' AND to_fqn='App\\Renderable'", 1),
    ("extends resolved",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\FancyWidget' AND edge_type='EXTENDS' AND to_fqn='App\\Widget'", 1),
    ("use trait resolved",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Widget' AND edge_type='USES_TRAIT' AND to_fqn='App\\Loggable'", 1),
    ("parent:: resolves to base method",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\FancyWidget::render' AND to_fqn='App\\Widget::render'", 1),
    ("trait method resolved through hierarchy",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Widget::describe' AND to_fqn='App\\Loggable::log'", 1),

    # --- receiver typing (the resolution work) ---
    ("$x = new Foo() typed",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\build' AND to_fqn='App\\Widget::render' AND line=41", 1),
    ("receiver typed via static factory return type",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\build' AND to_fqn='App\\Widget::render' AND line=43", 1),
    ("receiver typed by chaining off another local",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\build' AND to_fqn='App\\Widget::render' AND line=45", 1),
    ("@var docblock typed",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\build' AND to_fqn='App\\Widget::render' AND line=48", 1),
    ("parameter type hint typed",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\build' AND to_fqn='App\\Widget::render' AND line=49", 1),
    ("aliased use resolved",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\build' AND to_fqn='App\\Support\\Helper::help'", 1),
    ("untyped receiver stays honest",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\build' AND edge_type='DYNAMIC_UNRESOLVED'", 1),
    ("builtin call dropped",
     "SELECT count(*) FROM edges WHERE raw_expression LIKE 'strlen%'", 0),

    # --- includes and top-level ---
    ("include resolved through __DIR__ concat",
     "SELECT count(*) FROM edges WHERE from_fqn='file:entry.php' AND edge_type='INCLUDES' AND to_fqn='lib.php'", 1),
    ("plain include resolved",
     "SELECT count(*) FROM edges WHERE from_fqn='file:entry.php' AND edge_type='INCLUDES' AND to_fqn='support.php'", 1),
    ("top-level call attributed to file",
     "SELECT count(*) FROM edges WHERE from_fqn='file:entry.php' AND to_fqn='App\\Widget::render'", 1),
    ("fully qualified new resolved",
     "SELECT count(*) FROM edges WHERE from_fqn='file:entry.php' AND to_fqn='App\\Widget::__construct'", 1),

    # --- external references ---
    # Widget is indexed, DateTime is not; both resolve, only one is lookup-able.
    ("indexed target is not external",
     "SELECT count(*) FROM edges WHERE to_fqn='App\\Widget::render' AND is_external=1", 0),
    ("unindexed target is flagged external",
     "SELECT count(*) FROM edges WHERE to_fqn='App\\Outside::helper' AND is_external=1", 1),
    ("unresolved edges are never flagged external",
     "SELECT count(*) FROM edges WHERE edge_type='DYNAMIC_UNRESOLVED' AND is_external=1", 0),
    # The four buckets must partition the edge table exactly. Reporting quotes
    # these numbers, so a leak between them would misstate the headline ratio.
    ("edge buckets partition the table exactly",
     """SELECT (SELECT count(*) FROM edges WHERE edge_type='DYNAMIC_UNRESOLVED')
             + (SELECT count(*) FROM edges WHERE edge_type<>'DYNAMIC_UNRESOLVED' AND is_external=1)
             + (SELECT count(*) FROM edges WHERE edge_type<>'DYNAMIC_UNRESOLVED' AND to_fqn IS NULL)
             + (SELECT count(*) FROM edges WHERE edge_type<>'DYNAMIC_UNRESOLVED'
                                             AND to_fqn IS NOT NULL AND is_external=0)
             = (SELECT count(*) FROM edges)""", 1),

    # --- guarded declarations ---
    ("function inside if (!function_exists()) indexed",
     "SELECT count(*) FROM symbols WHERE fqn='global\\cgm_helper' AND type='function'", 1),
    ("its docblock kept",
     "SELECT docblock FROM symbols WHERE fqn='global\\cgm_helper'", '/** Builds a widget. */'),
    ("class inside if (!class_exists()) indexed",
     "SELECT count(*) FROM symbols WHERE fqn='GuardedThing::go'", 1),
    ("call in a guarded function belongs to the function",
     "SELECT count(*) FROM edges WHERE from_fqn='global\\cgm_helper' AND to_fqn='App\\Factory::make'", 1),
    ("...and not to the file",
     "SELECT count(*) FROM edges WHERE from_fqn='file:helpers.php' AND to_fqn='App\\Factory::make'", 0),
    ("guard condition and top-level call stay at file scope",
     "SELECT count(*) FROM edges WHERE from_fqn='file:helpers.php' AND to_fqn='global\\cgm_helper'", 1),

    # --- legacy name resolution ---
    ("upper-case AS alias and wrong-case class both resolve",
     "SELECT count(*) FROM edges WHERE from_fqn='Legacy\\run' AND to_fqn='App\\Support\\Helper::help'", 2),
    ("new static resolves to the enclosing class",
     "SELECT count(*) FROM edges WHERE from_fqn='Legacy\\Base::create' AND to_fqn='Legacy\\Base::__construct'", 1),
    ("new parent resolves to the parent class",
     "SELECT count(*) FROM edges WHERE from_fqn='Legacy\\Child::again' AND to_fqn='Legacy\\Base::__construct'", 1),
    ("no class is ever literally named static/self/parent",
     "SELECT count(*) FROM edges WHERE to_fqn LIKE '%\\static::%' OR to_fqn LIKE '%\\self::%' "
     "OR to_fqn LIKE '%\\parent::%'", 0),
    ("unknown unqualified function falls back to global, like PHP",
     "SELECT count(*) FROM edges WHERE from_fqn='Legacy\\run' AND to_fqn='global\\customTrim'", 1),
    ("leading-backslash built-in dropped, never doubled",
     "SELECT count(*) FROM edges WHERE to_fqn LIKE '%array_pop%'", 0),
    ("fully qualified function call resolved",
     "SELECT count(*) FROM edges WHERE from_fqn='Legacy\\run' AND to_fqn='Legacy\\run'", 1),
    ("polyfill of a built-in is indexed",
     "SELECT count(*) FROM symbols WHERE fqn='global\\mb_substr'", 1),
    ("...but calls still go to the built-in, not the polyfill",
     "SELECT count(*) FROM edges WHERE to_fqn='global\\mb_substr'", 0),
    ("built-in imported with `use function` is dropped like any built-in",
     "SELECT count(*) FROM edges WHERE to_fqn LIKE '%sprintf%'", 0),
    ("unresolved call keeps its method name",
     "SELECT count(*) FROM edges WHERE edge_type='DYNAMIC_UNRESOLVED' AND callee_name='uniquereportname'", 1),

    # --- typed properties as receivers ---
    ("declared property type types $this->prop",
     "SELECT count(*) FROM edges WHERE from_fqn='Props\\Service::work' AND to_fqn='Props\\Repo::find'", 1),
    ("@var docblock on a property (nullable union)",
     "SELECT count(*) FROM edges WHERE from_fqn='Props\\Service::work' AND to_fqn='App\\Widget::render'", 1),
    ("promoted constructor property typed",
     "SELECT count(*) FROM edges WHERE from_fqn='Props\\Service::work' AND to_fqn='Props\\Mailer::send'", 1),
    ("promoted constructor property indexed",
     "SELECT count(*) FROM symbols WHERE fqn='Props\\Service::$mailer' AND type='property' "
     "AND visibility='private'", 1),
    ("constructor `new` assignment types the property",
     "SELECT count(*) FROM edges WHERE from_fqn='Props\\Service::work' AND to_fqn='Props\\Repo::save'", 1),
    ("constructor assignment from a typed parameter (aliased)",
     "SELECT count(*) FROM edges WHERE from_fqn='Props\\Service::work' AND to_fqn='App\\Support\\Helper::help'", 1),
    ("untyped and contradictory properties stay unresolved",
     "SELECT count(*) FROM edges WHERE from_fqn='Props\\Service::work' AND edge_type='DYNAMIC_UNRESOLVED' "
     "AND callee_name='find'", 2),
    ("local assigned from a typed property",
     "SELECT count(*) FROM edges WHERE from_fqn='Props\\Service::viaLocal' AND to_fqn='Props\\Repo::save'", 1),
    ("property type stored fully qualified",
     "SELECT return_type FROM symbols WHERE fqn='Props\\Service::$typed'", '\\Props\\Repo'),
    ("inherited property keeps the declaring file's imports",
     "SELECT count(*) FROM edges WHERE from_fqn='Other\\SubService::more' AND to_fqn='Props\\Repo::find'", 1),

    # --- Laravel facades ---
    ("facade forwards via @see; @see Foo::bar() is not a target",
     "SELECT return_type FROM symbols WHERE fqn='Fx\\Log'", '\\Fx\\LogManager|log'),
    ("facade call resolves to the class behind it",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Checkout::pay' AND to_fqn='Fx\\LogManager::error' "
     "AND raw_expression LIKE 'Log::%'", 1),
    ("@mixin is followed from a facade target; generics stripped",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Checkout::pay' "
     "AND to_fqn IN ('Fx\\Connection::raw', 'Fx\\Builder::where')", 2),
    ("facade target that declares the method wins over its @mixin",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Checkout::pay' "
     "AND to_fqn IN ('Fx\\Connection::table', 'Fx\\DatabaseManager::connection')", 2),
    ("@see wins over a contract accessor",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Checkout::pay' AND to_fqn='Fx\\RealGate::allows'", 1),
    ("X::class accessor without @see",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Checkout::pay' AND to_fqn='Fx\\BillingService::charge'", 1),
    ("facade's own static method stays on the facade",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Checkout::pay' AND to_fqn='Fx\\Facade::swap'", 1),
    ("unknown method and unbound container-key facade keep the facade target",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Checkout::pay' "
     "AND to_fqn IN ('Fx\\Log::nothing', 'Fx\\Cache::get')", 2),
    ("facade subclass inherits the forwarding",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Checkout::pay' AND to_fqn='Fx\\LogManager::error' "
     "AND raw_expression LIKE 'AuditLog::%'", 1),

    # --- Laravel container ---
    ("core alias table: key and later classes bind to the first class",
     "SELECT count(*) FROM bindings WHERE (abstract='log' AND kind='key' "
     "OR abstract='Psr\\Log\\LoggerInterface' AND kind='class') AND concrete='Lx\\LogManager'", 2),
    ("self::class in the core table is the Application",
     "SELECT concrete FROM bindings WHERE abstract='app' AND kind='key'", 'Illuminate\\Foundation\\Application'),
    ("provider bindings: class, closure `new`, key; non-class bind() ignored",
     "SELECT count(*) FROM bindings WHERE file='app/Providers/AppServiceProvider.php'", 5),
    ("alias(Concrete::class, 'key') binds the key; an alias of a key is skipped",
     "SELECT count(*) FROM bindings WHERE abstract='reports' AND concrete='Lx\\Report' AND kind='key'", 1),
    ("global aliases from defaultAliases() and config/app.php",
     "SELECT group_concat(abstract || '=' || concrete, ',') FROM "
     "(SELECT abstract, concrete FROM bindings WHERE kind='alias' ORDER BY abstract)",
     'App=Illuminate\\Support\\Facades\\App,Cache=Lx\\CacheFacade,Shop=App\\Http\\Shop'),
    ("app('key')->m() resolves through the core alias table",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Shop::buy' AND to_fqn='Lx\\LogManager::error'", 2),
    ("app(Contract::class): project binding wins over vendor's",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Shop::buy' AND to_fqn='Lx\\StripeGateway::charge'", 1),
    ("resolve() and App::make() with a closure binding",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Shop::buy' AND to_fqn='Lx\\SystemClock::now'", 2),
    ("bare app() is the application; app()->make('key')",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Shop::buy' "
     "AND to_fqn IN ('Illuminate\\Foundation\\Application::runningInConsole', 'Lx\\Mailer::send')", 2),
    ("ambiguous and unknown keys stay unresolved",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Shop::buy' AND edge_type='DYNAMIC_UNRESOLVED' "
     "AND callee_name IN ('build', 'go') AND raw_expression NOT LIKE '%Thing%'", 2),
    ("container lookup assigned to a variable",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Shop::buy' AND to_fqn='Lx\\Dispatcher::listen' "
     "AND raw_expression LIKE '$events%'", 1),
    ("facade with a container-key accessor; project binding wins",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Shop::buy' AND to_fqn='Lx\\CacheManager::get'", 1),
    ("class-name string key builds that class",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Shop::buy' AND to_fqn='Lx\\Thing::go'", 1),
    ("$this->app->make() and $this->app['key'] in a provider",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Providers\\AppServiceProvider::boot' "
     "AND to_fqn IN ('Lx\\StripeGateway::charge', 'Lx\\Dispatcher::listen')", 2),
    ("namespaced resolve() is not the container helper",
     "SELECT edge_type FROM edges WHERE from_fqn='Promise\\Chain::run' AND raw_expression LIKE '%->now()'",
     'DYNAMIC_UNRESOLVED'),
    ("global aliases apply to global names only",
     "SELECT group_concat(to_fqn, ',') FROM (SELECT to_fqn FROM edges WHERE "
     "(file='routes/web.php' OR raw_expression LIKE 'Cache::nothing%') AND edge_type='CALLS' "
     "AND to_fqn NOT LIKE 'global%' ORDER BY to_fqn)",
     'App\\Http\\Cache::nothing,App\\Http\\Shop::buy,Illuminate\\Container\\Container::make,'
     'Lx\\CacheManager::get,Lx\\SystemClock::now'),

    # --- typed call receivers and Eloquent ---
    ("docblock @return $this stored as static; relation return keeps its model",
     "SELECT group_concat(return_type, ',') FROM (SELECT return_type FROM symbols WHERE fqn IN "
     "('Illuminate\\Database\\Eloquent\\Builder::where', 'App\\Models\\User::posts', "
     "'Illuminate\\Database\\Eloquent\\Builder::first') ORDER BY fqn)",
     '\\Illuminate\\Database\\Eloquent\\Relations\\HasMany<\\App\\Models\\Post>,static'),
    ("static call on a model goes to the Eloquent builder",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Feed::run' "
     "AND to_fqn='Illuminate\\Database\\Eloquent\\Builder::where'", 2),
    ("local scopes: on the model, down a builder chain, via @mixin, on a relation, on a variable",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Feed::run' "
     "AND to_fqn='App\\Models\\Post::scopePublished'", 5),
    ("builder method reached through its @mixin keeps the Eloquent builder type",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Feed::run' "
     "AND to_fqn='Illuminate\\Database\\Query\\Builder::select'", 1),
    ("relation method, then the relation's own method",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Feed::run' "
     "AND to_fqn IN ('App\\Models\\User::posts', 'Illuminate\\Database\\Eloquent\\Relations\\HasMany::create') "
     "AND raw_expression LIKE '%posts()%'", 5),
    ("relation property read is a call to the relation; attributes and writes are not",
     "SELECT group_concat(to_fqn || '@' || raw_expression, ',') FROM (SELECT to_fqn, raw_expression "
     "FROM edges WHERE from_fqn='App\\Models\\Feed::relations' ORDER BY line, raw_expression)",
     'App\\Models\\User::posts@$user->posts,App\\Models\\Post::author@$post->author,'
     'App\\Models\\Post::author@$post?->author'),
    ("events, jobs, policies: listeners (registered, discovered), job handlers, policy and gate abilities",
     "SELECT group_concat(to_fqn, ',') FROM (SELECT to_fqn FROM edges "
     "WHERE from_fqn='App\\Http\\Controllers\\ShopController::store' AND (to_fqn LIKE 'App\\Listeners%' "
     "OR to_fqn LIKE 'App\\Jobs%' OR to_fqn LIKE 'App\\Policies%') AND to_fqn NOT LIKE '%::dispatch' "
     "AND to_fqn NOT LIKE '%::__construct' ORDER BY line, id)",
     'App\\Listeners\\SendReceipt::handle,App\\Listeners\\Audit::__invoke,'
     'App\\Listeners\\SendReceipt::handle,App\\Listeners\\Audit::__invoke,'
     'App\\Listeners\\Audit::shipped,App\\Listeners\\SendReceipt::handleShipped,'
     'App\\Jobs\\ProcessOrder::handle,App\\Jobs\\ProcessOrder::handle,App\\Jobs\\ProcessOrder::handle,'
     'App\\Policies\\PostPolicy::update,App\\Policies\\PostPolicy::editPost,'
     'App\\Policies\\PostPolicy::create,App\\Policies\\PostPolicy::update,'
     'App\\Policies\\PostPolicy::admin'),
    ("event and policy registrations: $listen, Event::listen, discovery, $policies, Gate::define",
     "SELECT group_concat(kind || '=' || abstract || '>' || concrete, ',') FROM (SELECT * FROM bindings "
     "WHERE kind IN ('listen', 'listen_found', 'policy', 'gate') ORDER BY kind, abstract, concrete)",
     'gate=admin>App\\Policies\\PostPolicy::admin,'
     'listen=App\\Events\\OrderPlaced>App\\Listeners\\Audit::handle,'
     'listen=App\\Events\\OrderPlaced>App\\Listeners\\SendReceipt::handle,'
     'listen=App\\Events\\Shipped>App\\Listeners\\Audit::shipped,'
     'listen_found=App\\Events\\OrderPlaced>App\\Listeners\\SendReceipt::handle,'
     'listen_found=App\\Events\\Shipped>App\\Listeners\\SendReceipt::handleShipped,'
     'policy=App\\Models\\Feed>App\\Policies\\PostPolicy'),
    ("accessors and mutators: get/set{Studly}Attribute, an Attribute method on reads only",
     "SELECT group_concat(to_fqn || '@' || raw_expression, ',') FROM (SELECT to_fqn, raw_expression "
     "FROM edges WHERE from_fqn='App\\Models\\Feed::accessors' ORDER BY line, raw_expression)",
     'App\\Models\\User::getFullNameAttribute@$user->full_name,'
     'App\\Models\\User::setFullNameAttribute@$user->full_name,'
     'App\\Models\\User::nickName@$user->nick_name,'
     'App\\Models\\User::getFullNameAttribute@$user->fullName,'
     'App\\Models\\User::posts@$user->posts'),
    ("relation names in strings: path segments, closures, arrays, load on a collection",
     "SELECT group_concat(to_fqn || '@' || raw_expression, ',') FROM (SELECT to_fqn, raw_expression "
     "FROM edges WHERE from_fqn='App\\Models\\Feed::names' AND to_fqn LIKE 'App\\Models\\%' "
     "AND raw_expression NOT LIKE '$user->%' AND raw_expression NOT LIKE '%::%' "
     "ORDER BY line, to_fqn)",
     "App\\Models\\Post::author@with('author.posts'),App\\Models\\User::posts@with('author.posts'),"
     "App\\Models\\Post::author@has('author'),App\\Models\\User::posts@whereHas('posts'),"
     "App\\Models\\User::posts@load('posts:id'),App\\Models\\Post::author@load('author'),"
     "App\\Models\\User::posts@withCount('posts as n')"),
    ("relation property: collection for hasMany, the model for belongsTo",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Feed::run' "
     "AND (to_fqn='Illuminate\\Support\\Collection::sum' AND raw_expression LIKE '$user->posts->%' "
     "OR to_fqn='App\\Models\\User::posts' AND raw_expression LIKE 'Post::find%')", 2),
    ("first()/find() return the builder's model",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Feed::run' "
     "AND to_fqn='App\\Models\\Post::publish' AND raw_expression NOT LIKE '(new%' "
     "AND raw_expression NOT LIKE '$user%'", 1),
    ("(new X)->m() and static returns along a chain",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Feed::run' "
     "AND (to_fqn='App\\Models\\Post::publish' AND raw_expression LIKE '(new%' "
     "OR to_fqn='Illuminate\\Support\\Collection::filter' "
     "OR to_fqn='Illuminate\\Support\\Collection::sum' AND raw_expression LIKE '%filter()%')", 3),
    ("conditional return: no argument or null takes the null branch, an argument the other; "
     "a contract without the method goes to its bound class (AuthManager @mixin Guard)",
     "SELECT group_concat(to_fqn, ',') FROM (SELECT to_fqn FROM edges "
     "WHERE from_fqn='App\\Models\\Feed::helpers' AND to_fqn IS NOT NULL "
     "AND to_fqn NOT LIKE 'global%' AND edge_type != 'ROUTE' ORDER BY id)",
     'Illuminate\\Routing\\Redirector::route,Illuminate\\Routing\\Redirector::route,'
     'Illuminate\\Http\\RedirectResponse::with,Illuminate\\Routing\\Redirector::intended,'
     'Illuminate\\Session\\SessionManager::put,Illuminate\\Contracts\\Auth\\Factory::guard,'
     'Illuminate\\Contracts\\Auth\\Guard::user,Illuminate\\Contracts\\Auth\\Guard::user'),
    ("conditional return: a named argument or a branch naming no class stays unresolved",
     "SELECT group_concat(callee_name, ',') FROM (SELECT callee_name FROM edges "
     "WHERE from_fqn='App\\Models\\Feed::helpers' AND edge_type='DYNAMIC_UNRESOLVED' ORDER BY id)",
     'with,forget'),
    ("conditional return stored with the parameter position",
     "SELECT group_concat(return_type, ' ') FROM (SELECT return_type FROM symbols "
     "WHERE fqn IN ('global\\redirect', 'global\\session', 'global\\auth') ORDER BY fqn)",
     '?0:\\Illuminate\\Contracts\\Auth\\Factory:\\Illuminate\\Contracts\\Auth\\Guard '
     '?0:\\Illuminate\\Routing\\Redirector:\\Illuminate\\Http\\RedirectResponse '
     '?0:\\Illuminate\\Session\\SessionManager:'),
    ("function return type types the receiver; `: static` keeps it",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Feed::run' "
     "AND to_fqn='Illuminate\\Support\\Carbon::addDay'", 2),
    ("unknown model method keeps the model target; untyped chain, `mixed|X` and a base-class "
     "return type without the method stay unresolved",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Feed::run' "
     "AND (to_fqn='App\\Models\\Post::nothing' OR edge_type='DYNAMIC_UNRESOLVED' "
     "AND callee_name IN ('bar', 'addday', 'only'))", 4),
    ("a relation from a model's method is not on that model (an indexed type without the "
     "method stays unresolved); a collection's last() is one of its models",
     "SELECT group_concat(coalesce(to_fqn, edge_type), ',') FROM (SELECT to_fqn, edge_type FROM edges "
     "WHERE from_fqn='App\\Models\\Feed::run' AND callee_name IS NOT 'foo' "
     "AND (raw_expression LIKE '%->active()' OR raw_expression LIKE '%->publish()' "
     "AND raw_expression LIKE '$user%') ORDER BY line)",
     'DYNAMIC_UNRESOLVED,App\\Models\\Post::publish'),
    ("collection elements: foreach (relation property, get(), all(), by-ref pair), "
     "each() on a collection and a relation, chunk() rows, filter()->last()",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Shelf::run' "
     "AND to_fqn='App\\Models\\Book::read' AND raw_expression NOT IN ('$z->read()', '$d->read()')", 7),
    ("an unknown element leaves the variable as it was: an `@var` above the loop, an "
     "earlier assignment",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Shelf::run' "
     "AND to_fqn='App\\Models\\Book::read' AND raw_expression IN ('$z->read()', '$d->read()')", 2),
    ("map() and keys() drop the element; an unknown collection types nothing",
     "SELECT group_concat(raw_expression, ' ') FROM (SELECT raw_expression FROM edges "
     "WHERE from_fqn='App\\Models\\Shelf::run' AND edge_type='DYNAMIC_UNRESOLVED' "
     "AND callee_name='read' ORDER BY line)",
     '$this->books->map(fn ($x) => $x)->last()->read() $k->read() $u->read()'),
    ("a model's own methods still win over the builder",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Feed::run' "
     "AND to_fqn='Illuminate\\Database\\Eloquent\\Model::save'", 1),

    # --- Laravel auth user model ---
    ("config/auth.php: a model per guard and for the default guard; env() defaults count, "
     "a provider without a model gives none",
     "SELECT group_concat(abstract || '=' || concrete, ',') FROM (SELECT abstract, concrete "
     "FROM bindings WHERE kind='auth' ORDER BY abstract)",
     '=App\\Models\\User,admin=App\\Models\\Admin,ghost=App\\Models\\Ghost,'
     'web=App\\Models\\User'),
    ("user() is the default guard's model: $request->user(), auth()->user(), Auth::user(), "
     "through a local",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Account::show' "
     "AND to_fqn='App\\Models\\User::posts'", 5),
    ("a named guard: $request->user('admin'), auth('admin'), Auth::guard('admin')",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Http\\Account::show' "
     "AND to_fqn='App\\Models\\Admin::audit'", 3),
    ("guard() is a stateful guard; an unknown guard, one without a model or with an "
     "unindexed model stays unresolved",
     "SELECT group_concat(coalesce(to_fqn, edge_type), ',') FROM (SELECT to_fqn, edge_type "
     "FROM edges WHERE from_fqn='App\\Http\\Account::show' AND callee_name IS NOT 'user' "
     "AND (callee_name IS NOT NULL OR to_fqn LIKE '%::logout') ORDER BY id)",
     'Illuminate\\Contracts\\Auth\\StatefulGuard::logout,DYNAMIC_UNRESOLVED,'
     'DYNAMIC_UNRESOLVED,DYNAMIC_UNRESOLVED,DYNAMIC_UNRESOLVED'),

    # --- closure parameters and SoftDeletes ---
    ("closure param: nested where on the model, when() on a relation",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Search::run' "
     "AND to_fqn='App\\Models\\Post::scopePublished'", 2),
    ("closure param: whereHas() and with() follow the relation path",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Search::run' "
     "AND to_fqn IN ('App\\Models\\Item::scopeCheap', 'App\\Models\\Tag::scopeHot')", 2),
    ("closure param: join clause, sub-query builder, declared type",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Search::run' "
     "AND (to_fqn IN ('Illuminate\\Database\\Query\\JoinClause::on', "
     "'Illuminate\\Database\\Query\\Builder::select') "
     "OR to_fqn='Illuminate\\Database\\Eloquent\\Builder::where' AND raw_expression LIKE '$q->%')", 3),
    ("whereHas() on an unknown receiver: a builder of an unknown model, scope unresolved",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Search::run' "
     "AND edge_type='DYNAMIC_UNRESOLVED' AND callee_name='cheap'", 1),
    ("SoftDeletes macro goes to SoftDeletingScope and keeps the builder; not without the trait",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Search::run' "
     "AND to_fqn IN ('Illuminate\\Database\\Eloquent\\SoftDeletingScope::addWithTrashed', "
     "'App\\Models\\Order::scopePaid', 'App\\Models\\Post::withTrashed')", 3),

    ("scope's first parameter is a query on its model, typed or not, also inside a closure",
     "SELECT count(*) FROM edges WHERE from_fqn IN ('App\\Models\\Order::scopeRecent', "
     "'App\\Models\\Order::scopeStale') AND to_fqn='App\\Models\\Order::scopePaid'", 3),
    ("scopeX() outside a model keeps the declared parameter type",
     "SELECT count(*) FROM edges WHERE from_fqn='App\\Models\\Search::scopeOdd' "
     "AND to_fqn='Illuminate\\Database\\Eloquent\\Builder::where'", 1),

    # --- @method tags ---
    ("@method tags: name, what it returns (static, a class, none), docblock line",
     "SELECT group_concat(abstract || '=' || concrete || '@' || line, ',') FROM (SELECT abstract, "
     "concrete, line FROM bindings WHERE kind='method' AND abstract LIKE 'Mx%' ORDER BY rowid)",
     'Mx\\DateLike::addDays=static@5,Mx\\DateLike::flush=@6,Mx\\DateLike::pick=@7,'
     'Mx\\Clock::endOfDay=Mx\\Moment@16,Mx\\Clock::real=@17,Mx\\Clock::fromFormat=Mx\\Clock@18'),
    ("@method: found on an interface's parent, chained by its return type; a declared method "
     "wins; a chain on an untyped one stays unresolved",
     "SELECT group_concat(coalesce(to_fqn, edge_type) || ':' || is_external, ',') FROM "
     "(SELECT to_fqn, edge_type, is_external FROM edges WHERE from_fqn='Mx\\Calendar::run' "
     "AND coalesce(to_fqn, '') != 'Mx\\moment' ORDER BY line, to_fqn)",
     'Mx\\DateLike::addDays:1,Mx\\Moment::copy:0,Mx\\Clock::endOfDay:1,'
     'Mx\\DateLike::addDays:1,Mx\\Clock::real:0,Mx\\Clock::fromFormat:1,'
     'Mx\\Clock::real:0,DYNAMIC_UNRESOLVED:0,Mx\\DateLike::pick:1,Mx\\Clock::nope:1'),

    # --- interfaces, built-in ancestors, dynamic wheres ---
    ("a miss goes to an implemented interface (its methods, then its @method tags), then a known PHP built-in ancestor (static "
     "ones chain), then a sole unknown external parent class (never an interface); `__call` keeps the rest "
     "unresolved; "
     "`whereX()` is the query builder's dynamicWhere and chains to a scope",
     "SELECT group_concat(coalesce(to_fqn, edge_type) || ':' || is_external, ',') FROM "
     "(SELECT to_fqn, edge_type, is_external FROM edges WHERE from_fqn='Bx\\Client::run' "
     "AND coalesce(to_fqn, '') NOT IN ('Bx\\stamp', 'Bx\\fields') ORDER BY line, to_fqn)",
     'Bx\\Shape::area:0,Bx\\Shape::tagged:1,DateTime::format:1,DateTime::modify:1,DYNAMIC_UNRESOLVED:0,'
     'RuntimeException::getMessage:1,Some\\Vendor\\Base::anything:1,'
     'App\\Models\\Order::scopePaid:0,Illuminate\\Database\\Query\\Builder::dynamicWhere:0,'
     'DYNAMIC_UNRESOLVED:0'),

    ("a catch variable takes the caught class; a multi-catch names none",
     "SELECT group_concat(coalesce(to_fqn, edge_type) || ':' || is_external, ',') FROM "
     "(SELECT to_fqn, edge_type, is_external FROM edges WHERE from_fqn='Bx\\Client::guard' "
     "ORDER BY line, to_fqn)",
     'RuntimeException::getMessage:1,DYNAMIC_UNRESOLVED:0'),

    # --- inferred return types ---
    ("a method or function without a declared type returns what its `return` statements agree on "
     "(null/false branches and nested closures aside); `return $this` is static; disagreeing "
     "branches, arrays and cycles stay unknown",
     "SELECT group_concat(coalesce(to_fqn, edge_type) || ':' || is_external, ',') FROM "
     "(SELECT to_fqn, edge_type, is_external FROM edges WHERE from_fqn='Ix\\Client::run' "
     "AND coalesce(to_fqn, '') NOT LIKE 'Ix\\Repo::%' AND coalesce(to_fqn, '') != 'Ix\\build' "
     "ORDER BY line, to_fqn)",
     'Ix\\Item::save:0,Ix\\Item::save:0,Ix\\Item::save:0,DYNAMIC_UNRESOLVED:0,'
     'DYNAMIC_UNRESOLVED:0,DYNAMIC_UNRESOLVED:0,Ix\\Item::save:0,Ix\\Item::save:0,'
     'Ix\\Item::save:0,Ix\\Item::save:0'),
    ("inferred return types are stored only where nothing is declared",
     "SELECT group_concat(fqn || '=' || substr(coalesce(return_type, '-'), 1, 1), ',') FROM "
     "(SELECT fqn, return_type FROM symbols WHERE fqn LIKE 'Ix\\Repo::%' OR fqn = 'Ix\\build' "
     "ORDER BY id)",
     'Ix\\Repo::$item=\\,Ix\\Repo::make={,Ix\\Repo::maybe={,Ix\\Repo::me=s,'
     'Ix\\Repo::mixed={,Ix\\Repo::arr=-,Ix\\Repo::loopA={,Ix\\Repo::loopB={,'
     'Ix\\Repo::viaVar={,Ix\\Repo::getter={,Ix\\Repo::nested={,Ix\\build={'),

    # --- Eloquent attribute casts ---
    ("a model attribute reads as its cast: $dates, $casts, casts(), timestamps, SoftDeletes' "
     "deleted_at, an enum, a caster's get(), a framework cast; an untyped cast shadows a relation; "
     "the nearest class decides; $timestamps = false and non-models give nothing",
     "SELECT group_concat(coalesce(to_fqn, edge_type) || ':' || is_external, ',') FROM "
     "(SELECT to_fqn, edge_type, is_external FROM edges WHERE from_fqn='App\\Models\\Calendar::run' "
     "ORDER BY line, to_fqn)",
     'Illuminate\\Support\\Carbon::addDay:0,Illuminate\\Support\\Carbon::addDay:0,'
     'Carbon\\CarbonImmutable::addDay:1,Illuminate\\Support\\Carbon::addDay:0,'
     'Illuminate\\Support\\Carbon::addDay:0,App\\Models\\Status::label:0,'
     'App\\Models\\Money::format:0,Illuminate\\Support\\Collection::sum:0,'
     'DYNAMIC_UNRESOLVED:0,DYNAMIC_UNRESOLVED:0,DYNAMIC_UNRESOLVED:0,'
     'Illuminate\\Support\\Carbon::addDay:0,DYNAMIC_UNRESOLVED:0,DYNAMIC_UNRESOLVED:0'),
    ("casts are stored as kind 'cast' bindings, later sources winning",
     "SELECT group_concat(abstract || '=' || concrete, ',') FROM (SELECT abstract, concrete FROM "
     "bindings WHERE kind='cast' AND abstract LIKE 'App\\Models\\Draft::%' ORDER BY abstract)",
     'App\\Models\\Draft::created_at=,App\\Models\\Draft::status=,App\\Models\\Draft::updated_at='),

    # --- trait properties typed by the classes using the trait ---
    ("trait $this->prop call resolves when every using class agrees on the target",
     "SELECT count(*) FROM edges WHERE from_fqn='Tp\\Crud::show' AND to_fqn='Tp\\BaseRepo::find'", 1),
    ("trait $this->prop call stays unresolved when using classes disagree or miss",
     "SELECT count(*) FROM edges WHERE from_fqn='Tp\\Crud::show' AND edge_type='DYNAMIC_UNRESOLVED' "
     "AND callee_name IN ('only', 'nowhere')", 2),
    ("abstract base using a trait defers to its subclass's property type",
     "SELECT count(*) FROM edges WHERE from_fqn='Tp\\Listing::index' AND to_fqn='Tp\\BaseRepo::find'", 1),
    ("one untyped leaf user keeps a trait $this->prop call unresolved",
     "SELECT count(*) FROM edges WHERE from_fqn='Tp\\Loose::index' AND edge_type='DYNAMIC_UNRESOLVED'", 1),
    ("users overriding the method resolve a trait $this->prop call to their shared base; "
     "a user typed by a missing class of an indexed namespace is left out",
     "SELECT count(*) FROM edges WHERE from_fqn='Tp\\Override::index' AND to_fqn='Tp\\BaseRepo::find'", 1),

    # --- docblock element types ---
    ("element types from @param, @return and @var: Foo[], Collection<int, Foo>, Collection|Foo[]",
     "SELECT group_concat(raw_expression, ' ') FROM (SELECT raw_expression FROM edges "
     "WHERE from_fqn='El\\Box::run' AND to_fqn='El\\Item::go' ORDER BY line)",
     '$a->go() $b->go() $c->first()->go() $one->go() $d->go() $this->coll()->first()->go() '
     '$e->go() $r->go()'),
    ("@var Collection<int, Foo> on a local types its elements",
     "SELECT count(*) FROM edges WHERE from_fqn='El\\Box::run' AND to_fqn='El\\Other::go' "
     "AND raw_expression='$m->go()'", 1),
    ("an array is no receiver; a union tag, a non-collection class, stdClass[] and string[] give "
     "no element; an element tag leaves the variable as it was",
     "SELECT group_concat(coalesce(to_fqn, edge_type), ',') FROM (SELECT to_fqn, edge_type FROM edges "
     "WHERE from_fqn='El\\Box::run' AND raw_expression IN ('$amb->go()', '$list->go()', '$f->go()', "
     "'$g->go()', '$h->go()', '$this->items()->go()', '$o->go()') ORDER BY line)",
     'DYNAMIC_UNRESOLVED,DYNAMIC_UNRESOLVED,DYNAMIC_UNRESOLVED,DYNAMIC_UNRESOLVED,'
     'DYNAMIC_UNRESOLVED,DYNAMIC_UNRESOLVED,El\\Other::go'),
    ("an assignment outranks an untyped parameter's @param",
     "SELECT to_fqn FROM edges WHERE from_fqn='El\\Box::reassigned' AND raw_expression='$x->go()'",
     'El\\Other::go'),

    ("property element types: @var Foo[], array<K, Foo>, Collection<int, Foo>, promoted @param, "
     "inherited",
     "SELECT group_concat(from_fqn || ' ' || raw_expression || ' ' || to_fqn, '; ') FROM (SELECT * "
     "FROM edges WHERE from_fqn IN ('El\\Holder::run', 'El\\Sub::more') AND raw_expression LIKE '$_->go()' "
     "ORDER BY line)",
     'El\\Holder::run $a->go() El\\Item::go; El\\Holder::run $b->go() El\\Other::go; '
     'El\\Holder::run $c->go() El\\Other::go; El\\Holder::run $d->go() El\\Item::go; '
     'El\\Sub::more $e->go() El\\Other::go'),
    ("$this->coll->first() is one element of a typed collection property",
     "SELECT to_fqn FROM edges WHERE raw_expression='$this->coll->first()->go()'", 'El\\Item::go'),
    ("property symbols store the element, qualified",
     "SELECT group_concat(return_type, ' ') FROM (SELECT return_type FROM symbols "
     "WHERE parent_class='El\\Holder' AND type='property' ORDER BY line_start, fqn)",
     '#array<\\El\\Item> \\Illuminate\\Support\\Collection<\\El\\Item> #array<\\El\\Other> '
     '#array<\\El\\Item> \\El\\Other<\\El\\Item> \\Illuminate\\Support\\Collection<\\El\\Other>'),
    ("an array property is no receiver; a union keeps the class it names",
     "SELECT group_concat(coalesce(to_fqn, edge_type), ',') FROM (SELECT to_fqn, edge_type FROM edges "
     "WHERE from_fqn='El\\Holder::run' AND raw_expression IN ('$this->plain->go()', "
     "'$this->either->go()') ORDER BY line)", 'DYNAMIC_UNRESOLVED,El\\Other::go'),

    # --- conditional returns on methods ---
    ("a method's @return ($key is null ? A : B) is stored as a conditional",
     "SELECT return_type FROM symbols WHERE fqn='Cr\\Req::file'", '?0:\\Cr\\Bag:\\Cr\\Upload'),
    ("the call's arguments pick a method's conditional branch; a template default picks "
     "@phpstan-return's",
     "SELECT group_concat(raw_expression || ' ' || to_fqn, '; ') FROM (SELECT * FROM edges "
     "WHERE from_fqn='Cr\\Req::run' AND to_fqn IN ('Cr\\Upload::store', 'Cr\\Bag::all', "
     "'Cr\\Resp::json') ORDER BY line)",
     "$this->file('a')->store() Cr\\Upload::store; $this->file()->all() Cr\\Bag::all; "
     "$this->file(null)->all() Cr\\Bag::all; $this->file($k)->store() Cr\\Upload::store; "
     "$this->query()->all() Cr\\Bag::all; $p->post('u')->json() Cr\\Resp::json; "
     "$f->store() Cr\\Upload::store"),
    ("an SplFileInfo method on an indexed subclass is the built-in's",
     "SELECT to_fqn FROM edges WHERE from_fqn='Cr\\Req::run' AND raw_expression='$f->getSize()'",
     'SplFileInfo::getSize'),
    ("a branch naming no class outranks the inferred return; a bare union stays ambiguous",
     "SELECT count(*) FROM edges WHERE from_fqn='Cr\\Req::run' AND edge_type='DYNAMIC_UNRESOLVED' "
     "AND raw_expression IN ('$this->query(''a'')->all()', '$p->put(''u'')->json()')", 2),

    # --- template bounds ---
    ("a property typed by a class template stores its default or bound, an unbound one nothing",
     "SELECT group_concat(fqn || '=' || coalesce(return_type, ''), ' ') FROM (SELECT * FROM symbols "
     "WHERE parent_class='Tb\\Rel' AND type='property' ORDER BY line_start)",
     'Tb\\Rel::$token=\\Tb\\Token Tb\\Rel::$related=\\Tb\\Base Tb\\Rel::$value= Tb\\Rel::$own='),
    ("a template's declared default wins over its bound",
     "SELECT to_fqn FROM edges WHERE raw_expression='$this->token->revoke()'", 'Tb\\Token::revoke'),
    ("calls through a bounded template resolve to the bound's method (property, return, "
     "method @param)",
     "SELECT group_concat(raw_expression, '; ') FROM (SELECT * FROM edges WHERE from_fqn "
     "IN ('Tb\\Rel::run', 'Tb\\Rel::take') AND to_fqn='Tb\\Base::go' ORDER BY line)",
     '$this->related->go(); $this->getRelated()->go(); $m->go()'),
    ("an unbound template is no class: unresolved, never an external Tb\\TValue",
     "SELECT edge_type || ' ' || coalesce(to_fqn, '') FROM edges WHERE from_fqn='Tb\\Rel::run' "
     "AND raw_expression='$this->value->go()'", 'DYNAMIC_UNRESOLVED '),

    # --- Laravel routes ---
    ("route: provider prefix and $namespace (not the commented-out one) qualify 'C@m'",
     "SELECT to_fqn FROM edges WHERE edge_type='ROUTE' AND from_fqn=\'route:GET /api/legacy\'", 'Rt\\Http\\LegacyController::show'),
    ("route: a 'C@m' action inherited from a parent resolves to the declaring class",
     "SELECT to_fqn FROM edges WHERE edge_type='ROUTE' AND from_fqn=\'route:POST /api/inh\'", 'Rt\\Http\\RtBaseController::rtInherited'),
    ("route: apiResource()->only() registers just the listed actions",
     "SELECT count(*) FROM symbols WHERE type='route' AND fqn LIKE 'route:% /api/photos%'", 2),
    ("route: a resource parameter is the singular of its name",
     "SELECT to_fqn FROM edges WHERE edge_type='ROUTE' AND from_fqn=\'route:GET /api/photos/{photo}\'", 'Rt\\Http\\PhotoController::show'),
    ("route: resource()->except() drops actions; update is PUT and PATCH",
     "SELECT group_concat(substr(fqn, 7, instr(fqn, ' ') - 7), ',') FROM (SELECT fqn FROM symbols "
     "WHERE type='route' AND fqn LIKE 'route:% /api/user-categories%' ORDER BY fqn)",
     'GET,GET,GET,PATCH,PUT'),
    ("route: a hyphenated resource names its parameter with an underscore",
     "SELECT count(*) FROM symbols WHERE fqn='route:PATCH /api/user-categories/{user_category}'", 1),
    ("route: only('show') as a string; 'statuses' singularizes to 'status'",
     "SELECT group_concat(fqn, ' ') FROM symbols WHERE type='route' AND fqn LIKE '%order-statuses%'",
     'route:GET /api/order-statuses/{order_status}'),
    ("route: match() registers one route per verb",
     "SELECT count(*) FROM edges WHERE edge_type='ROUTE' "
     "AND to_fqn='Rt\\Http\\Admin\\PanelController::rtBoth'", 2),
    ("route: view and closure routes are symbols without a ROUTE edge",
     "SELECT count(*) FROM symbols s WHERE fqn IN ('route:GET /api/welcome', 'route:GET /api/fn') "
     "AND NOT EXISTS (SELECT 1 FROM edges e WHERE e.from_fqn = s.fqn AND e.edge_type = 'ROUTE')", 2),
    # --- Blade views ---
    ("blade: every view has a file symbol, calls or not",
     "SELECT count(*) FROM symbols WHERE type='file' AND fqn IN ("
     "'file:resources/views/partials/card.blade.php', 'file:resources/views/layouts/app.blade.php')", 2),
    ("blade: @extends includes the layout, on its own line",
     "SELECT to_fqn || ':' || line FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' AND raw_expression LIKE '@extends%'",
     'file:resources/views/layouts/app.blade.php:1'),
    ("blade: @inject types the variable through the container",
     "SELECT line FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' AND to_fqn='App\\Services\\Stats::title'", 3),
    ("blade: @foreach element typed from a docblock return type",
     "SELECT line FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' AND to_fqn='App\\Models\\BlPost::headline'", 5),
    ("blade: @include and @includeFirst (first existing view) reach the partial",
     "SELECT group_concat(line) FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' "
     "AND to_fqn='file:resources/views/partials/card.blade.php' AND is_external=0", '6,8'),
    ("blade: comments, @{{ }}, @verbatim, e-mail addresses and CSS @media make no edges",
     "SELECT count(*) FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' AND (line IN (9, 10, 11, 12) "
     "OR to_fqn IN ('App\\Services\\Stats::hidden', 'App\\Services\\Stats::verbatim'))", 0),
    ("blade: class component calls its constructor; bound and echoed attributes are calls",
     "SELECT group_concat(to_fqn, ',') FROM (SELECT to_fqn FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' "
     "AND line=13 ORDER BY to_fqn)",
     'App\\Services\\Stats::css,App\\Services\\Stats::level,App\\View\\Components\\Alert::__construct'),
    ("blade: anonymous components, index.blade.php, anonymousComponentPath, loadViewsFrom",
     "SELECT group_concat(to_fqn, ',') FROM (SELECT to_fqn FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' "
     "AND line BETWEEN 14 AND 17 AND is_external=0 ORDER BY line)",
     'file:resources/views/components/button.blade.php,'
     'file:resources/views/components/forms/input/index.blade.php,'
     'file:resources/views/ui/card.blade.php,'
     'file:vendor/acme/pkg/resources/views/components/badge.blade.php'),
    ("blade: an unregistered component namespace is an external view, not a guess",
     "SELECT to_fqn FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' AND line=18 AND is_external=1",
     'file:resources/views/vendor/unknown/components/thing.blade.php'),
    ("blade: @can/@elsecan/@cannot/@canany reach the policy method or the gate",
     "SELECT group_concat(to_fqn || '@' || line, ',') FROM (SELECT to_fqn, line FROM edges "
     "WHERE from_fqn='file:resources/views/can.blade.php' AND to_fqn LIKE 'App\\Policies%' "
     "ORDER BY line, id)",
     'App\\Policies\\PostPolicy::update@2,App\\Policies\\PostPolicy::admin@2,'
     'App\\Policies\\PostPolicy::editPost@3,App\\Policies\\PostPolicy::update@4,'
     'App\\Policies\\PostPolicy::create@4'),
    ("blade: Blade::component alias reaches the class",
     "SELECT to_fqn FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' AND line=29 AND raw_expression='<x-fancy>'",
     'App\\View\\Components\\Alert::__construct'),
    ("blade: $errors is a ViewErrorBag in every view",
     "SELECT to_fqn FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' AND line=19", 'Illuminate\\Support\\ViewErrorBag::first'),
    ("blade: multi-line echo, @php docblock, @if and slot keep their lines",
     "SELECT group_concat(line) FROM (SELECT line FROM edges WHERE from_fqn='file:resources/views/pages/home.blade.php' AND to_fqn IN ("
     "'App\\Services\\Stats::total', 'App\\Services\\Stats::ready', 'App\\Services\\Stats::footer') ORDER BY line)",
     '21,24,26,28'),
    ("blade: view() and View::make in PHP, ->view() into a view namespace",
     "SELECT group_concat(to_fqn || ':' || is_external, ',') FROM (SELECT to_fqn, is_external FROM edges "
     "WHERE edge_type='INCLUDES' AND from_fqn LIKE 'App\\Http\\Controllers\\HomeController::%' ORDER BY line)",
     'file:resources/views/pages/home.blade.php:0,file:resources/views/pages/missing.blade.php:1,'
     'file:vendor/acme/pkg/resources/views/mail/order.blade.php:0'),
    ("blade: registrations land in bindings",
     "SELECT group_concat(kind || '=' || abstract || '>' || concrete, ',') FROM (SELECT * FROM bindings "
     "WHERE kind IN ('view_ns', 'blade_anon', 'blade_alias') ORDER BY kind)",
     'blade_alias=fancy>App\\View\\Components\\Alert,blade_anon=ui>resources/views/ui,'
     'view_ns=pkg>vendor/acme/pkg/resources/views'),
    ("route: Route::view includes its view",
     "SELECT to_fqn FROM edges WHERE from_fqn='route:GET /api/welcome' AND edge_type='INCLUDES' "
     "AND is_external=0", 'file:resources/views/welcome.blade.php'),
    ("route: an invokable controller routes to __invoke",
     "SELECT to_fqn FROM edges WHERE edge_type='ROUTE' AND from_fqn=\'route:GET /api/invoke\'", 'Rt\\Http\\Admin\\PanelController::__invoke'),
    ("route: an include inside a controller group takes its prefix, name and controller",
     "SELECT to_fqn || ' ' || (SELECT signature LIKE '%name=admin.list%(via routes/api.php:13)' "
     "FROM symbols WHERE fqn='route:GET /api/admin/list') "
     "FROM edges WHERE from_fqn='route:GET /api/admin/list'",
     'Rt\\Http\\Admin\\PanelController::rtList 1'),
    ("route: a file reached through an include is not also read on its own",
     "SELECT count(*) FROM symbols WHERE fqn='route:GET /list'", 0),
    ("route: Route::group([...]) array attributes and an 'as' in the action",
     "SELECT to_fqn || ' ' || (SELECT signature LIKE '%name=old.panel %' FROM symbols "
     "WHERE fqn='route:GET /api/old/panel') FROM edges WHERE from_fqn='route:GET /api/old/panel'",
     'Rt\\Http\\Admin\\PanelController::rtLegacy 1'),
    ("route: Laravel 11 withRouting() mounts api with its apiPrefix, per application root",
     "SELECT group_concat(fqn || '@' || file, ' ') FROM (SELECT fqn, file FROM symbols "
     "WHERE type='route' AND file LIKE 'l11/%' ORDER BY fqn)",
     'route:GET /@l11/routes/web.php route:GET /v2/ping@l11/routes/api.php'),
    ("route: an include inside a group closure keeps its INCLUDES edge",
     "SELECT to_fqn FROM edges WHERE from_fqn='file:routes/api.php' AND edge_type='INCLUDES'",
     'crud.php'),

    ("route name: route(), to_route(), Redirect::route(), redirect()->route() and "
     "URL::signedRoute() reach the named route; PUT/PATCH is its first verb",
     "SELECT group_concat(to_fqn, ' | ') FROM (SELECT to_fqn FROM edges "
     "WHERE from_fqn='Rt\\Http\\RtLinks::go' AND edge_type='ROUTE' AND is_external=0 ORDER BY id)",
     'route:GET /api/legacy | route:GET /api/old/panel | route:GET /api/admin/list | '
     'route:PUT /api/user-categories/{user_category} | route:GET /api/photos/{photo}'),
    ("route name: an unknown name is an external route:<name>; $request->route() and "
     "route($x) are no route edge",
     "SELECT group_concat(to_fqn || ':' || is_external, ' ') FROM edges "
     "WHERE from_fqn='Rt\\Http\\RtLinks::go' AND edge_type='ROUTE' AND is_external=1",
     'route:rt.nope:1'),
    ("route name: a {{ route() }} in a view reaches the route",
     "SELECT count(*) FROM edges WHERE file LIKE 'resources/views/%' AND edge_type='ROUTE' "
     "AND to_fqn='route:GET /api/admin/list'", 1),

    ("view vars: compact(), ->with() and ->withAuthor() type a view's variables",
     "SELECT group_concat(to_fqn, ' ') FROM (SELECT to_fqn FROM edges "
     "WHERE file='resources/views/vv/show.blade.php' AND line IN (1, 2) ORDER BY id)",
     'Vv\\Post::title Vv\\Author::name'),
    ("view vars: an @include sees its parent's variables, its own data, and loop variables",
     "SELECT group_concat(file || '=' || to_fqn, ' ') FROM (SELECT file, to_fqn FROM edges "
     "WHERE file IN ('resources/views/vv/partial.blade.php', 'resources/views/vv/partial2.blade.php', "
     "'resources/views/vv/sib.blade.php') AND edge_type='CALLS' ORDER BY file, id)",
     'resources/views/vv/partial.blade.php=Vv\\Author::name '
     'resources/views/vv/partial.blade.php=Vv\\Post::author '
     'resources/views/vv/partial2.blade.php=Vv\\Author::name '
     'resources/views/vv/sib.blade.php=Vv\\Post::title'),
    ("view vars: @each types its item variable by the collection's element",
     "SELECT to_fqn FROM edges WHERE file='resources/views/vv/row.blade.php'", 'Vv\\Post::title'),
    ("view vars: disagreeing sites, unreadable data and variables nothing passes stay unresolved",
     "SELECT count(*) FROM edges WHERE edge_type='DYNAMIC_UNRESOLVED' AND callee_name='title' AND ("
     "file IN ('resources/views/vv/mixed.blade.php', 'resources/views/vv/opaque.blade.php') "
     "OR (file='resources/views/vv/show.blade.php' AND line=9))", 3),

    ("view vars: View::composer data reaches the views its pattern matches; View::share every view",
     "SELECT group_concat(to_fqn, ' ') FROM (SELECT to_fqn FROM edges "
     "WHERE file='resources/views/vv/composed.blade.php' ORDER BY id)",
     'Vv\\Author::name Vv\\Post::title'),

    ("livewire: wire: actions and $this in a component's view call its methods, in a "
     "<x-> tag too; wire:model, wire:loading and $refresh do not",
     "SELECT group_concat(line || '=' || to_fqn || '=' || raw_expression, ' ') FROM (SELECT line, to_fqn, "
     "raw_expression FROM edges WHERE file='resources/views/livewire/cart/cart-panel.blade.php' "
     "AND to_fqn LIKE 'App\\Http\\Livewire\\%' ORDER BY line, id)",
     '2=App\\Http\\Livewire\\Cart\\CartPanel::add=wire:click="add" '
     '3=App\\Http\\Livewire\\Cart\\CartPanel::remove=wire:click.prevent="remove" '
     '6=App\\Http\\Livewire\\Cart\\CartPanel::total=wire:click="total" '
     '7=App\\Http\\Livewire\\Cart\\CartPanel::total=$this->total()'),
    ("livewire: public properties are view variables, in includes too; private ones are not",
     "SELECT group_concat(file || ':' || line || '=' || coalesce(to_fqn, edge_type), ' ') FROM (SELECT file, line, "
     "to_fqn, edge_type FROM edges WHERE file LIKE 'resources/views/livewire/cart/%' AND "
     "(to_fqn LIKE '%LwItem::label' OR callee_name='label' OR to_fqn LIKE '%::remove') ORDER BY file, line)",
     'resources/views/livewire/cart/cart-panel.blade.php:2=App\\Models\\LwItem::label '
     'resources/views/livewire/cart/cart-panel.blade.php:3=App\\Http\\Livewire\\Cart\\CartPanel::remove '
     'resources/views/livewire/cart/cart-panel.blade.php:9=DYNAMIC_UNRESOLVED '
     'resources/views/livewire/cart/part.blade.php:1=App\\Models\\LwItem::label '
     'resources/views/livewire/cart/part.blade.php:2=App\\Http\\Livewire\\Cart\\CartPanel::remove'),
    ("livewire: the view render() names maps it to its component",
     "SELECT to_fqn FROM edges WHERE file='resources/views/livewire/tags/list.blade.php'",
     'App\\Http\\Livewire\\LabelList::delete'),
    ("livewire: <livewire:x> / @livewire('x') call mount(), else render(); an unknown one is "
     "external; <livewire:styles/> is none; wire: outside a component view is unresolved",
     "SELECT group_concat(line || '=' || coalesce(to_fqn, edge_type) || '/' || is_external, ' ') FROM "
     "(SELECT line, to_fqn, edge_type, is_external FROM edges WHERE file='resources/views/lwpage.blade.php' ORDER BY line, id)",
     '1=App\\Http\\Livewire\\Cart\\CartPanel::mount/0 2=App\\Http\\Livewire\\LabelList::render/0 '
     '4=App\\Http\\Livewire\\Missing\\Thing/1 5=DYNAMIC_UNRESOLVED/0'),

    ("either: `a ?? b`, `a ?: b` and a ternary type a receiver when both sides agree; a null or "
     "[] side is neutral; disagreeing or unknown sides stay unresolved, or keep the earlier type",
     "SELECT group_concat(line || '=' || coalesce(to_fqn, edge_type), ' ') FROM (SELECT line, to_fqn, "
     "edge_type FROM edges WHERE from_fqn='Ee\\EeUse::a' AND (to_fqn LIKE '%::title' OR callee_name='title') "
     "ORDER BY line)",
     '8=Ee\\Post::title 9=Ee\\Post::title 10=Ee\\Post::title 11=DYNAMIC_UNRESOLVED '
     '12=DYNAMIC_UNRESOLVED 13=Ee\\Post::title 14=Ee\\Post::title'),

    ("either: a `@var Foo[]` tag gives a built-in iterable (`Generator`) its element",
     "SELECT to_fqn FROM edges WHERE from_fqn='Ee\\EeUse::b' AND line=20", 'Ee\\Post::title'),

    # --- bookkeeping ---
    ("files table populated", "SELECT count(*) FROM files", 83),
    ("file stat recorded for incremental", "SELECT count(*) FROM files WHERE size > 0 AND mtime_ns > 0", 83),
]


def run_selftest(only: Optional[str] = None, list_only: bool = False) -> None:
    """
    Builds an index over a bundled PHP fixture and asserts known-good results.

    Self-contained: needs no target project, so it can be run anywhere to check
    that a change to the parser or resolver has not regressed behaviour.
    `only` keeps the checks whose description contains it (case-insensitive);
    `list_only` prints every description without a verdict. Both still build
    every fixture: the descriptions of the function checks exist only once run.
    """
    import tempfile

    failures: List[str] = []
    passed = 0
    needle = only.lower() if only else None

    def report(desc: str, ok: bool, detail: str) -> None:
        nonlocal passed
        if needle and needle not in desc.lower():
            return
        if list_only:
            print(f"  {desc}")
        elif ok:
            passed += 1
            print(f"  ok    {desc}")
        else:
            failures.append(f"{desc}: {detail}")
            print(f"  FAIL  {desc}: {detail}")

    with tempfile.TemporaryDirectory(prefix='cgm-selftest-') as tmp:
        src_dir = os.path.join(tmp, 'src')
        os.makedirs(src_dir)
        for name, content in SELFTEST_FIXTURE.items():
            os.makedirs(os.path.dirname(os.path.join(src_dir, name)), exist_ok=True)
            with open(os.path.join(src_dir, name), 'w', encoding='utf-8') as fp:
                fp.write(content)

        db_path = os.path.join(tmp, 'selftest.sqlite')
        print("Running cgm self-test on bundled PHP fixture...")
        print(f"  fixture: {len(SELFTEST_FIXTURE)} files, {len(SELFTEST_CHECKS)} checks\n")

        # Index into a throwaway DB without touching the user's registry.
        _selftest_build_index(src_dir, db_path)

        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        for desc, sql, expected in SELFTEST_CHECKS:
            try:
                row = cur.execute(sql).fetchone()
                actual = row[0] if row else None
            except Exception as e:
                actual = f"<error: {e}>"
            report(desc, actual == expected, f"expected {expected!r}, got {actual!r}")

        # Query-layer behaviour that is not a plain SQL assertion.
        print()
        for desc, ok, detail in (_selftest_query_checks(db_path, src_dir) + _selftest_js_checks()
                                 + _selftest_ops_checks() + _selftest_pool_checks(src_dir)):
            report(desc, ok, detail)
        conn.close()

    if list_only:
        return
    total = passed + len(failures)
    if total == 0:
        print(f"\nNo check matches --only {only!r}.")
        sys.exit(1)
    print("\n" + "=" * 50)
    if failures:
        print(f"SELF-TEST FAILED: {len(failures)} of {total} checks failed")
        print("=" * 50)
        for f in failures:
            print(f"  - {f}")
        sys.exit(1)
    print(f"SELF-TEST PASSED: {passed}/{total} checks")
    print("=" * 50)


# ---- Public test corpus (portable Layer 2) ---------------------------------------
# tests/corpus is a synthetic tree (legacy PHP, a small Laravel app, a Nuxt frontend,
# ExtJS) checked into the repo; tests/golden.tsv is every row cgm stores for it. Any
# change to extraction or resolution shows up as a diff, on any machine.

def corpus_dump(db_path: str) -> str:
    """Every stored row that describes the code, sorted, as TSV sections."""
    conn = sqlite3.connect(db_path)

    def cell(v: Any) -> str:
        if v is None:
            return ''
        return str(v).replace('\\', '\\\\').replace('\t', '\\t').replace('\n', '\\n')

    sections = [
        ('files', "SELECT file, has_error FROM files"),
        ('symbols', "SELECT file, line_start, line_end, type, fqn, signature, visibility, is_static, "
                    "is_abstract, parent_class, return_type FROM symbols"),
        ('edges', "SELECT file, line, edge_type, from_fqn, to_fqn, is_external, callee_name, "
                  "raw_expression FROM edges"),
        ('bindings', "SELECT file, line, kind, abstract, concrete FROM bindings"),
    ]
    out: List[str] = []
    try:
        for name, sql in sections:
            rows = sorted(tuple('' if v is None else v for v in r) for r in conn.execute(sql))
            out.append(f"# {name} ({len(rows)})")
            out.extend('\t'.join(cell(v) for v in r) for r in rows)
    finally:
        conn.close()
    return '\n'.join(out) + '\n'


def run_corpus_check(corpus: str, golden: Optional[str], update: bool) -> None:
    """Indexes `corpus` into a throwaway DB and diffs the dump against `golden`."""
    import difflib
    import tempfile
    corpus = os.path.abspath(corpus)
    if not os.path.isdir(corpus):
        raise CgmError(f"Corpus '{corpus}' is not a directory.")
    golden = golden or os.path.join(os.path.dirname(corpus), 'golden.tsv')
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix='cgm-corpus-') as tmp:
        db = os.path.join(tmp, 'corpus.sqlite')
        _selftest_build_index(corpus, db)
        dump = corpus_dump(db)
    if update:
        with open(golden, 'w', encoding='utf-8', newline='\n') as fp:
            fp.write(dump)
        print(f"Wrote {golden} ({dump.count(chr(10))} lines) in {time.time() - t0:.1f}s.")
        return
    if not os.path.exists(golden):
        raise CgmError(f"No golden file at '{golden}'; create it with --update-golden.")
    with open(golden, encoding='utf-8') as fp:
        expected = fp.read()
    if dump == expected:
        print(f"CORPUS MATCHES GOLDEN: {dump.count(chr(10))} rows ({time.time() - t0:.1f}s)")
        return
    diff = list(difflib.unified_diff(expected.splitlines(), dump.splitlines(),
                                     'golden', 'now', lineterm='', n=1))
    changed = sum(1 for l in diff if l[:1] in '+-' and l[:3] not in ('+++', '---'))
    for line in diff[:80]:
        print(line)
    if len(diff) > 80:
        print(f"... {len(diff) - 80} more diff lines")
    print(f"CORPUS DIFFERS FROM GOLDEN: {changed} lines changed. If the change is intended, "
          f"re-run with --update-golden and commit {os.path.basename(golden)} with a note why.")
    sys.exit(1)


def _selftest_ops_checks() -> List[Tuple[str, bool, str]]:
    """Operational paths: the MCP tool layer across edits and re-indexes."""
    import shutil
    import tempfile
    results: List[Tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory(prefix='cgm-selftest-ops-') as tmp:
        src = os.path.join(tmp, 'src')
        os.makedirs(src)
        twice = os.path.join(src, 'twice.php')
        with open(twice, 'w', encoding='utf-8') as fp:
            fp.write('<?php\nif (PHP_VERSION_ID >= 80000) {\n'
                     '    function cgm_twice() { return "first"; }\n} else {\n'
                     '    function cgm_twice() { return "second"; }\n}\n')
        with open(os.path.join(src, 'lake.php'), 'w', encoding='utf-8') as fp:
            fp.write('<?php\nnamespace Ns;\nfunction helper() { return 1; }\n'
                     'function cgmXfoo($x) { $x->go(); return helper() + strlen("a"); }\n')
        db = os.path.join(tmp, 'ops.sqlite')
        _selftest_build_index(src, db)
        tools = {name: fn for name, _desc, fn in mcp_tool_functions(db)}

        literal = [r['fqn'] for r in find_symbols(db, 'cgm_')['symbols']]
        namespaced = [r['fqn'] for r in find_symbols(db, 'Ns\\cgmX')['symbols']]
        fragment = list_file_symbols(db, 'l_ke')['total']
        results.append((
            "find and file match '_' literally; a backslash query still matches",
            'Ns\\cgmXfoo' not in literal and 'global\\cgm_twice' in literal
            and namespaced == ['Ns\\cgmXfoo'] and fragment == 0,
            f"literal={literal} namespaced={namespaced} fragment={fragment}"
        ))

        second = tools['cgm_code']('global\\cgm_twice', 'twice.php', 5)
        results.append((
            "dashboard passes FQNs through data-fqn, not inline handlers; renders possible callers",
            "quickSearch('${" not in HTML_DASHBOARD and 'data-fqn="${escapeHtml(c.from_fqn)}"' in HTML_DASHBOARD
            and 'possibleRows(callersRes.value.possible)' in HTML_DASHBOARD,
            "inline quickSearch handler or missing possible-callers rendering"
        ))
        results.append((
            "MCP cgm_code pins the second same-file declaration by line",
            'return "second"' in second and 'return "first"' not in second,
            repr(second)
        ))

        before = tools['cgm_find']('cgm_')
        reader = sqlite3.connect(db)
        old_count = reader.execute("SELECT count(*) FROM symbols").fetchone()[0]
        with open(os.path.join(src, 'more.php'), 'w', encoding='utf-8') as fp:
            fp.write('<?php\nfunction cgm_more() { return 1; }\n')
        _selftest_build_index(src, db)
        after = tools['cgm_find']('cgm_')
        held = reader.execute("SELECT count(*) FROM symbols").fetchone()[0]
        reader.close()
        fresh = sqlite3.connect(db)
        new_count = fresh.execute("SELECT count(*) FROM symbols").fetchone()[0]
        fresh.close()
        results.append((
            "a full index replaces the DB atomically; open readers keep the old snapshot",
            held == old_count and new_count == old_count + 1,
            f"old={old_count} held={held} new={new_count}"
        ))

        # A persist that dies half-way leaves the previous index and no temp file.
        try:
            persist_index(db, [], [], [], set(), {'root_path': object()})
            crashed = False
        except Exception:
            crashed = True
        check = sqlite3.connect(db)
        survived = check.execute("SELECT count(*) FROM symbols").fetchone()[0]
        check.close()
        leftovers = [f for f in os.listdir(tmp) if '.tmp.' in f]
        current = index_schema_is_current(db)
        old_fmt = os.path.join(tmp, 'old-format.sqlite')
        shutil.copyfile(db, old_fmt)
        downgrade = sqlite3.connect(old_fmt)
        downgrade.execute("UPDATE meta SET value = '2' WHERE key = 'index_format'")
        downgrade.commit()
        downgrade.close()
        results.append((
            "an index of an older index_format is not current (incremental rebuilds once)",
            current and not index_schema_is_current(old_fmt),
            f"current={current}"
        ))
        results.append((
            "a failed full index keeps the old DB and removes its temp file",
            crashed and survived == new_count and not leftovers,
            f"crashed={crashed} symbols={survived} leftovers={leftovers}"
        ))
        results.extend(_selftest_dashboard_checks(tmp, src, db))
        results.append((
            "MCP cache is dropped when the index is rebuilt",
            'cgm_more' not in before and 'cgm_more' in after,
            f"before={before!r} after={after!r}"
        ))

        tools['cgm_code']('global\\cgm_more')
        with open(os.path.join(src, 'more.php'), 'w', encoding='utf-8') as fp:
            fp.write('<?php\n// edited\nfunction cgm_more() { return 2; }\n')
        edited = tools['cgm_code']('global\\cgm_more')
        results.append((
            "MCP cgm_code re-checks staleness after the file is edited",
            'changed since indexing' in edited,
            repr(edited)
        ))
        status = tools['cgm_status']()
        results.append((
            "MCP cgm_status reports the edited file and the buckets, in under 600 chars",
            'STALE: 1 files edited, 0 deleted' in status and 'more.php' in status
            and 'in this codebase' in status and len(status) < 600,
            repr(status)
        ))
    results.extend(_selftest_drift_checks())
    results.extend(_selftest_registry_checks())
    results.extend(_selftest_trace_checks())
    return results


def _selftest_dashboard_checks(tmp: str, src: str, db: str) -> List[Tuple[str, bool, str]]:
    """Drives DashboardRequestHandler in-process against a throwaway ~/.cgm."""
    import io
    import threading
    import urllib.error
    import urllib.request
    results: List[Tuple[str, bool, str]] = []
    g = globals()
    saved = (g['CGM_DIR'], g['CGM_DBS_DIR'], g['REGISTRY_PATH'])
    g['CGM_DIR'] = os.path.join(tmp, 'cgm-home')
    g['CGM_DBS_DIR'] = os.path.join(g['CGM_DIR'], 'dbs')
    g['REGISTRY_PATH'] = os.path.join(g['CGM_DIR'], 'registry.json')

    from http.server import ThreadingHTTPServer

    class Quiet(dashboard_handler_class()):
        allowed_hosts = {"127.0.0.1", "localhost", "::1"}

        def log_message(self, *args) -> None:
            pass

    httpd = None
    try:
        save_registry({'opsproj': {'root_path': src, 'db_path': db}})
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Quiet)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{httpd.server_address[1]}/api/projects/opsproj/reindex"

        port = httpd.server_address[1]

        def post(headers: Optional[Dict[str, str]] = None) -> Tuple[int, Any]:
            if headers is None:
                headers = {'Content-Type': 'application/json', 'X-CGM-Request': '1',
                           'Origin': f'http://127.0.0.1:{port}'}
            req = urllib.request.Request(url, data=b'{"incremental": true}', method='POST',
                                         headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read() or b'{}')

        no_header = post({'Content-Type': 'application/json'})
        other_port = post({'Content-Type': 'application/json', 'X-CGM-Request': '1',
                           'Origin': 'http://localhost:3000'})
        plain = post({'Content-Type': 'text/plain', 'X-CGM-Request': '1'})
        results.append((
            "dashboard POST: no X-CGM-Request -> 403, another localhost port -> 403, "
            "text/plain -> 415",
            no_header[0] == 403 and other_port[0] == 403 and plain[0] == 415,
            f"no_header={no_header} other_port={other_port} plain={plain}"
        ))
        with project_index_lock('opsproj'):
            locked = post()
        with contextlib.redirect_stdout(io.StringIO()):
            free = post()
        with urllib.request.urlopen(url.rsplit('/', 2)[0], timeout=30) as resp:
            listed = json.loads(resp.read())['projects'][0]
        bucket_sum = (listed.get('internal_edges') or 0) + (listed.get('external_edges') or 0) \
            + (listed.get('untargeted_edges') or 0) + listed.get('unresolved_edges', 0)
        results.append((
            "dashboard project list reports the three buckets",
            listed.get('internal_pct', 'N/A') != 'N/A' and bucket_sum == listed['edges']
            and listed['internal_edges'] == 1 and 'languages' in listed,
            f"listed={listed}"
        ))
        results.append((
            "dashboard re-index under a held lock answers 409 JSON; free, it indexes",
            locked[0] == 409 and 'already being indexed' in locked[1].get('error', '')
            and free[0] == 200,
            f"locked={locked} free={free[0]}"
        ))
    finally:
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        g['CGM_DIR'], g['CGM_DBS_DIR'], g['REGISTRY_PATH'] = saved
    return results


def _selftest_pool_checks(src_dir: str) -> List[Tuple[str, bool, str]]:
    """
    Pass 1 through the process pool (forced on for the small fixture) must equal
    the single-process run (hard constraint 13), and a worker that dies on one
    file must cost that file only.
    """
    results: List[Tuple[str, bool, str]] = []
    files = collect_php_files(src_dir, [])
    indexed_at = '2026-01-01T00:00:00+00:00'
    serial = parse_files(files, src_dir, indexed_at, 1, verbose=False)
    crash = 'props.php'
    g = globals()
    saved = (g['PARALLEL_MIN_FILES'], g['PARALLEL_CHUNK'])
    g['PARALLEL_MIN_FILES'], g['PARALLEL_CHUNK'] = 1, 20
    try:
        pooled = parse_files(files, src_dir, indexed_at, 2, verbose=False)
        os.environ['CGM_SELFTEST_CRASH_ON'] = crash
        try:
            crashed = parse_files(files, src_dir, indexed_at, 2, verbose=False)
        finally:
            del os.environ['CGM_SELFTEST_CRASH_ON']
    finally:
        g['PARALLEL_MIN_FILES'], g['PARALLEL_CHUNK'] = saved

    def rows(r: ParseResult, skip: str = '') -> tuple:
        return ([s for s in r.symbols if s.file != skip], [e for e in r.raw_edges if e.file != skip],
                [f for f in r.file_rows if f[0] != skip], [b for b in r.bindings if b.file != skip])

    results.append((
        "pass 1 in the process pool equals the single-process run",
        rows(pooled) == rows(serial) and pooled.failed == serial.failed,
        f"symbols {len(pooled.symbols)} vs {len(serial.symbols)}, "
        f"edges {len(pooled.raw_edges)} vs {len(serial.raw_edges)}"
    ))
    results.append((
        "a worker dying on one file fails that file only; the rest is indexed in order",
        crashed.failed == [(crash, WORKER_DIED_ERROR)] and rows(crashed) == rows(serial, crash)
        and any(s.file == crash for s in serial.symbols),
        f"failed={crashed.failed} symbols={len(crashed.symbols)}"
    ))
    return results


def _selftest_drift_checks() -> List[Tuple[str, bool, str]]:
    """--incremental counts its runs, and hands global files to a full index."""
    import tempfile
    results: List[Tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory(prefix='cgm-selftest-drift-') as tmp:
        src = os.path.join(tmp, 'src')
        for rel, body in (('app/Thing.php', '<?php\nclass Thing { function a() { return 1; } }\n'),
                          ('routes/web.php', '<?php\nRoute::get("/a", "ThingController@a");\n'),
                          ('front/tsconfig.json', '{"compilerOptions": {}}\n'),
                          ('front/src/app.ts', 'export function go() { return 1; }\n')):
            os.makedirs(os.path.dirname(os.path.join(src, rel)), exist_ok=True)
            with open(os.path.join(src, rel), 'w', encoding='utf-8') as fp:
                fp.write(body)
        db = os.path.join(tmp, 'drift.sqlite')
        _selftest_build_index(src, db)
        files = collect_php_files(src, [])
        rels = [os.path.relpath(f, src) for f in files]

        def meta(key: str) -> Optional[str]:
            return _stored_meta(db, key)

        fresh = (meta('incremental_runs'), meta('files_changed_since_full'))
        with open(os.path.join(src, 'app/Thing.php'), 'a', encoding='utf-8') as fp:
            fp.write('// edit\n')
        incremental_update(db, src, files, 'now', 1, verbose=False)
        counted = (meta('incremental_runs'), meta('files_changed_since_full'))
        status = format_status(get_index_status(db))
        results.append((
            "--incremental counts its runs and changed files; cgm_status warns about drift",
            fresh == ('0', '0') and counted == ('1', '1')
            and '1 incremental update since the last full index (1 file change)' in status,
            f"fresh={fresh} counted={counted} status={status!r}"
        ))

        with open(os.path.join(src, 'routes/web.php'), 'a', encoding='utf-8') as fp:
            fp.write('// edit\n')
        res = incremental_update(db, src, files, 'later', 1, verbose=False)
        results.append((
            "a changed route file sends --incremental to a full index, writing nothing",
            res.full_reason == 'routes/web.php (route file) changed' and res.parse is None
            and meta('incremental_runs') == '1' and meta('indexed_at') == 'now',
            f"reason={res.full_reason!r} runs={meta('incremental_runs')}"
        ))

        stored = meta('config_fingerprint')
        before = config_fingerprint(src, rels)
        os.utime(os.path.join(src, 'front/tsconfig.json'))
        touched = config_fingerprint(src, rels)
        with open(os.path.join(src, 'front/tsconfig.json'), 'w', encoding='utf-8') as fp:
            fp.write('{"compilerOptions": {"paths": {"@/*": ["src/*"]}}}\n')
        edited = config_fingerprint(src, rels)
        results.append((
            "the stored config fingerprint tracks tsconfig content, not its mtime",
            stored == before == touched != edited and 'front/tsconfig.json' in stored,
            f"stored={stored} edited={edited}"
        ))
    return results


def _selftest_registry_checks() -> List[Tuple[str, bool, str]]:
    """Registry writes from concurrent runs, `remove` cleanup, private store."""
    import io
    import subprocess
    import tempfile
    import threading
    results: List[Tuple[str, bool, str]] = []
    g = globals()
    saved = (g['CGM_DIR'], g['CGM_DBS_DIR'], g['REGISTRY_PATH'])
    with tempfile.TemporaryDirectory(prefix='cgm-selftest-reg-') as tmp:
        home = os.path.join(tmp, 'home')
        g['CGM_DIR'] = os.path.join(home, '.cgm')
        g['CGM_DBS_DIR'] = os.path.join(g['CGM_DIR'], 'dbs')
        g['REGISTRY_PATH'] = os.path.join(g['CGM_DIR'], 'registry.json')
        try:
            os.makedirs(g['CGM_DIR'], mode=0o755)
            os.chmod(g['CGM_DIR'], 0o755)

            def hammer(i: int) -> None:
                for _ in range(15):
                    _update_registry(f"t{i}", tmp, os.path.join(tmp, f"t{i}.sqlite"), 'now', {}, [])
            threads = [threading.Thread(target=hammer, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            hammered = sorted(load_registry())
            mode = os.stat(g['CGM_DIR']).st_mode & 0o777
            results.append((
                "concurrent registry updates lose no entry; ~/.cgm is made 0700",
                hammered == [f"t{i}" for i in range(8)] and mode == 0o700,
                f"entries={hammered} mode={oct(mode)}"
            ))

            env = dict(os.environ, HOME=home)
            procs = []
            for name in ('pa', 'pb'):
                src = os.path.join(tmp, name)
                os.makedirs(src)
                with open(os.path.join(src, 'a.php'), 'w', encoding='utf-8') as fp:
                    fp.write(f'<?php\nfunction {name}_f() {{ return 1; }}\n')
                procs.append(subprocess.Popen(
                    [sys.executable, os.path.abspath(__file__), 'index', name, src, '--jobs', '1'],
                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE))
            errors = [p.communicate(timeout=120)[1].decode() for p in procs]
            both = {'pa', 'pb'} <= set(load_registry())
            results.append((
                "two index runs of different projects at once both land in the registry",
                both and all(p.returncode == 0 for p in procs),
                f"registry={sorted(load_registry())} stderr={errors}"
            ))

            lock_file = os.path.join(g['CGM_DIR'], 'pa.lock')
            had_lock = os.path.exists(lock_file)
            with contextlib.redirect_stdout(io.StringIO()):
                with project_index_lock('pb'):
                    try:
                        run_remove('pb')
                        refused = False
                    except CgmLockedError:
                        refused = True
                run_remove('pa')
                try:
                    run_remove('nosuch')
                except CgmError:
                    pass
            left = sorted(load_registry())
            stray = os.path.exists(os.path.join(g['CGM_DIR'], 'nosuch.lock'))
            results.append((
                "remove deletes the project's lock file (none left for an unknown name) and "
                "refuses while it is being indexed",
                had_lock and not os.path.exists(lock_file) and refused and not stray
                and 'pa' not in left and 'pb' in left,
                f"had_lock={had_lock} refused={refused} stray={stray} left={left}"
            ))
        finally:
            g['CGM_DIR'], g['CGM_DBS_DIR'], g['REGISTRY_PATH'] = saved
    return results


def _selftest_trace_checks() -> List[Tuple[str, bool, str]]:
    """`trace` across an HTTP edge, `--to`, cycles and the row cap."""
    import tempfile
    results: List[Tuple[str, bool, str]] = []
    files = {
        'routes/web.php': "<?php\nuse App\\Http\\OrderController;\n"
                          "Route::post('/orders/{id}/pay', [OrderController::class, 'pay']);\n",
        'app/Http/OrderController.php': "<?php\nnamespace App\\Http;\nuse App\\PaymentService;\n"
                                        "class OrderController {\n"
                                        "    public function pay(int $id) { (new PaymentService())->charge($id); }\n}\n",
        'app/PaymentService.php': "<?php\nnamespace App;\nclass PaymentService {\n"
                                  "    public function charge(int $id) { return $this->log($id); }\n"
                                  "    public function log(int $id) { return $this->charge($id); }\n}\n",
        'front/api.ts': "export async function pay(id: number) {\n"
                        "  return await $fetch(`/orders/${id}/pay`, { method: 'POST' })\n}\n",
    }
    with tempfile.TemporaryDirectory(prefix='cgm-selftest-trace-') as tmp:
        src = os.path.join(tmp, 'src')
        for rel, body in files.items():
            os.makedirs(os.path.dirname(os.path.join(src, rel)), exist_ok=True)
            with open(os.path.join(src, rel), 'w', encoding='utf-8') as fp:
                fp.write(body)
        db = os.path.join(tmp, 'trace.sqlite')
        _selftest_build_index(src, db)

        up = get_trace(db, 'App\\PaymentService::charge', 'up', 3)
        chain = {r['fqn']: r['depth'] for r in up['nodes']}
        entries = {e['fqn']: e['chain'] for e in up['entries']}
        results.append((
            "trace up crosses the HTTP edge: controller 1, route 2, JS caller 3 hops; "
            "the route is an entry point with its chain; the log() cycle ends",
            chain.get('App\\Http\\OrderController::pay') == 1
            and chain.get('route:POST /orders/{id}/pay') == 2 and chain.get('front/api.ts:pay') == 3
            and entries.get('route:POST /orders/{id}/pay') == [
                'App\\Http\\OrderController::pay', 'App\\PaymentService::charge']
            and chain.get('App\\PaymentService::log') == 1,
            f"nodes={chain} entries={entries}"
        ))
        path = get_trace(db, 'front/api.ts:pay', 'down', 5, to='App\\PaymentService::log')
        hops = [h['to'] for h in path['path'] or []]
        none = get_trace(db, 'front/api.ts:pay', 'down', 2, to='App\\PaymentService::log')
        results.append((
            "trace --to prints one shortest path, or says there is none within the depth",
            hops == ['route:POST /orders/{id}/pay', 'App\\Http\\OrderController::pay',
                     'App\\PaymentService::charge', 'App\\PaymentService::log']
            and none['path'] is None and 'no path' in format_trace(none),
            f"hops={hops} none={none['path']}"
        ))
        capped = get_trace(db, 'App\\PaymentService::charge', 'up', 3, limit=1)
        text = format_trace(capped)
        results.append((
            "trace caps its rows and states the true total",
            capped['returned'] == 1 and capped['total'] == 4 and 'showing 1 of 4 callers' in text,
            text
        ))
    return results


def _selftest_build_index(src_dir: str, db_path: str) -> None:
    """Runs the two indexing passes straight into db_path, bypassing the registry."""
    indexed_at = datetime.now(timezone.utc).isoformat()
    php_files = collect_php_files(src_dir, [])
    parsed = parse_files(php_files, src_dir, indexed_at, 1, verbose=False)
    add_routes(parsed, src_dir, php_files, indexed_at)
    bindings = binding_rows(parsed.bindings)
    resolver = HierarchyResolver(parsed.symbols, [r[:4] for r in bindings])
    final_edges = resolve_edges(resolver, parsed.raw_edges)
    persist_index(
        db_path, parsed.symbols, final_edges, parsed.file_rows, resolver.symbol_fqns,
        {'root_path': src_dir, 'indexed_at': indexed_at}, bindings)


def _selftest_query_checks(db_path: str, src_dir: str) -> List[Tuple[str, bool, str]]:
    """Checks output capping, disambiguation and staleness at the query layer."""
    results: List[Tuple[str, bool, str]] = []

    capped = find_symbols(db_path, 'e', limit=3)
    results.append((
        "find caps results and reports the true total",
        capped['returned'] == 3 and capped['total'] > 3 and capped['truncated'],
        f"returned={capped['returned']} total={capped['total']} truncated={capped['truncated']}"
    ))

    text = format_find(capped)
    results.append((
        "capped find output carries a truncation note",
        'showing 1-3 of' in text,
        f"tail={text.splitlines()[-1] if text else '<empty>'}"
    ))

    paged = find_symbols(db_path, 'e', limit=3, offset=3)
    results.append((
        "find paging returns a different page",
        bool(paged['symbols']) and paged['symbols'] != capped['symbols'],
        "offset page matched the first page"
    ))

    # An empty page past the start tells you nothing about the total; reporting
    # `offset` as the total would be a confident lie.
    over = find_symbols(db_path, 'e', limit=3, offset=100000)
    results.append((
        "paging past the end still reports the real total",
        over['returned'] == 0 and over['total'] == capped['total'] and not over['truncated'],
        f"total={over['total']} expected={capped['total']}"
    ))
    ranked = find_symbols(db_path, 'Helper', limit=2)
    exact = find_symbols(db_path, 'App\\Support\\Helper', limit=2)
    results.append((
        "find ranks the exact short name first, then by file; an exact FQN leads its members",
        [s['fqn'] for s in ranked['symbols']][:1] == ['App\\Support\\Helper']
        and ranked['total'] == 6
        and [s['fqn'] for s in exact['symbols']] == ['App\\Support\\Helper',
                                                     'App\\Support\\Helper::help'],
        f"ranked={[s['fqn'] for s in ranked['symbols']]} exact={[s['fqn'] for s in exact['symbols']]}"
    ))
    empty = find_symbols(db_path, 'zzzz-no-such-symbol')
    results.append((
        "a query with no matches reports total 0",
        empty['total'] == 0 and empty['returned'] == 0,
        f"total={empty['total']}"
    ))

    route_callers = format_callers(get_callers(db_path, 'Rt\\Http\\PhotoController::show'))
    results.append((
        "callers lists a route as a ROUTE row in the frozen CALL format",
        route_callers == 'CALL | route:GET /api/photos/{photo} | routes/api.php:6 | ROUTE',
        repr(route_callers)
    ))
    route_code = format_code(get_symbol_code(db_path, 'route:GET /api/admin/list'))
    results.append((
        "code on a route leads with what the include context resolved",
        route_code.startswith("// route: GET /api/admin/list name=admin.list middleware=api -> "
                              "Rt\\Http\\Admin\\PanelController@rtList (via routes/api.php:13)\n"
                              "Route::get('/list', 'rtList')"),
        repr(route_code)
    ))

    fresh = get_symbol_code(db_path, 'App\\Widget::render')
    results.append((
        "code returns the symbol body and is not flagged stale",
        not fresh['stale'] and 'return $this->label;' in fresh['code'],
        f"stale={fresh['stale']} code={fresh['code']!r}"
    ))

    # Mutating the file on disk must be detected via the recorded hash.
    target = os.path.join(src_dir, 'support.php')
    with open(target, 'r+', encoding='utf-8') as fp:
        body = fp.read()
        fp.seek(0)
        fp.write('<?php\n// shifted\n' + body[6:])
    after = get_symbol_code(db_path, 'App\\Support\\Helper::help')
    results.append((
        "code flags a file edited after indexing",
        after['stale'],
        "edited file was not reported stale"
    ))

    hot = get_callers(db_path, 'App\\Widget::render', limit=2)
    results.append((
        "callers cap and expose a grouped overview",
        hot['returned'] <= 2 and hot['total'] >= 2 and bool(hot['groups']),
        f"returned={hot['returned']} total={hot['total']} groups={len(hot['groups'])}"
    ))

    # Line indices must be derived the same way they were recorded: on b'\n'
    # alone. str.splitlines() also breaks on form feed and the Unicode
    # separators, which silently shifts every line after the first such byte.
    odd = get_symbol_code(db_path, 'Odd::target')
    results.append((
        "line ranges survive form feed and U+2028 in the source",
        'CORRECT' in odd['code'] and 'after()' not in odd['code'],
        f"got {odd['code']!r}"
    ))
    odd_last = get_symbol_code(db_path, 'Odd::last')
    results.append((
        "line ranges stay aligned after an exotic break",
        'return 3;' in odd_last['code'],
        f"got {odd_last['code']!r}"
    ))

    # A raw expression is a verbatim source slice and may span lines or run to
    # kilobytes; emitted as-is it breaks the one-edge-per-line contract.
    multi = get_callees(db_path, 'App\\Multiline::run')
    exprs = [e['raw_expression'] or '' for e in multi['edges']]
    results.append((
        "raw expressions are flattened to one line and bounded",
        bool(exprs) and all('\n' not in e and len(e) <= MAX_EXPRESSION_CHARS for e in exprs),
        f"exprs={[e[:40] for e in exprs]}"
    ))
    rendered = format_callees(multi)
    results.append((
        "every rendered callee row is exactly one line",
        all(ln.startswith('CALL | ') or ln.startswith('-- ') for ln in rendered.splitlines()),
        f"rendered={rendered[:160]!r}"
    ))

    synthetic = {
        "fqn": "Dup", "file": "a.php", "line_start": 1, "line_end": 2,
        "code": "x", "stale": False, "ambiguous": True,
        "alternatives": [
            {"location": f"f{i}.php:1-2"} for i in range(41)
        ],
    }
    header = format_code(synthetic).splitlines()[0]
    results.append((
        "ambiguity warning names a few alternatives, not all 41",
        'and 36 more' in header and len(header) < 400,
        f"len={len(header)} header={header[:120]!r}"
    ))

    listing = list_file_symbols(db_path, 'lib.php')
    kinds = {s['type'] for s in listing['symbols']}
    results.append((
        "file listing returns every declared kind in one file",
        listing['total'] > 5 and {'class', 'method', 'property', 'constant'} <= kinds,
        f"total={listing['total']} kinds={sorted(kinds)}"
    ))
    by_basename = list_file_symbols(db_path, 'entry.php')
    results.append((
        "file listing accepts a bare basename",
        by_basename['total'] > 0,
        f"total={by_basename['total']}"
    ))

    typed = find_symbols(db_path, 'Widget', types=['class'])
    results.append((
        "find --type narrows to the requested kind",
        typed['total'] > 0 and all(s['type'] == 'class' for s in typed['symbols']),
        f"types={[s['type'] for s in typed['symbols']]}"
    ))

    impls = get_implementors(db_path, 'App\\Widget')
    results.append((
        "impl finds subclasses and excludes call edges",
        any(e['from_fqn'] == 'App\\FancyWidget' for e in impls['edges'])
        and all(e['edge_type'] in RELATION_EDGE_TYPES for e in impls['edges']),
        f"edges={[(e['from_fqn'], e['edge_type']) for e in impls['edges']]}"
    ))
    supers = get_supertypes(db_path, 'App\\Widget')
    kinds = {e['edge_type'] for e in supers['edges']}
    results.append((
        "uses reports implemented interfaces and used traits",
        {'IMPLEMENTS', 'USES_TRAIT'} <= kinds,
        f"kinds={sorted(kinds)}"
    ))
    results.append((
        "relation rows are prefixed with the real edge type",
        format_relations(impls, 'to').startswith('EXTENDS'),
        f"first={format_relations(impls, 'to').splitlines()[0] if impls['edges'] else '<none>'}"
    ))

    # callers output is documented and parsed elsewhere; adding impl/uses must
    # not have changed it.
    callers_txt = format_callers(get_callers(db_path, 'App\\Widget'))
    results.append((
        "callers still uses the CALL prefix and still includes relations",
        all(ln.startswith('CALL | ') or ln.startswith('-- ') for ln in callers_txt.splitlines())
        and 'EXTENDS' in callers_txt,
        f"first={callers_txt.splitlines()[0] if callers_txt else '<empty>'}"
    ))

    # The volume summary only earns its place when it condenses something.
    flat = {"fqn": "X", "total": 9, "offset": 0, "limit": 1, "returned": 1,
            "truncated": True, "edges": [], "groups": [{"fqn": "A", "count": 1}]}
    peaked = dict(flat, groups=[{"fqn": "A", "count": 7}])
    results.append((
        "no volume summary when every group holds one edge",
        'top callers by volume' not in format_callers(flat),
        format_callers(flat)
    ))
    results.append((
        "volume summary still shown when it condenses something",
        'top callers by volume' in format_callers(peaked),
        format_callers(peaked)
    ))

    ext = get_callees(db_path, 'App\\build')
    ext_rows = [e for e in ext['edges'] if e.get('external')]
    results.append((
        "callees marks targets that are not in the index",
        any(e['to_fqn'] == 'App\\Outside::helper' for e in ext_rows)
        and '(external)' in format_callees(ext),
        f"external={[e['to_fqn'] for e in ext_rows]}"
    ))

    # PHP identifiers are case-insensitive; a caller may spell them differently.
    wrong_case = get_callers(db_path, 'app\\widget::RENDER')
    results.append((
        "wrong-case FQN resolves to the canonical spelling",
        wrong_case['total'] > 0 and wrong_case['fqn'] == 'App\\Widget::render',
        f"total={wrong_case['total']} fqn={wrong_case['fqn']!r}"
    ))


    # --- possible callers (receiver unknown, method name matches) ---
    unique = get_callers(db_path, 'Legacy\\Reporter::uniqueReportName')
    unique_txt = format_callers(unique)
    poss = unique.get("possible") or {}
    results.append((
        "possible caller listed when the method name is unique",
        poss.get("declared_in") == 1
        and [e["from_fqn"] for e in poss.get("edges", [])] == ['Legacy\\run']
        and "MAYBE | Legacy\\run | legacy.php:" in unique_txt,
        unique_txt))
    results.append((
        "possible callers never use the frozen CALL prefix",
        not any(ln.startswith('CALL |') for ln in unique_txt.splitlines()),
        unique_txt))
    ambiguous_txt = format_callers(get_callers(db_path, 'Legacy\\Reporter::render'))
    results.append((
        "shared method name is counted, not attributed",
        "MAYBE |" not in ambiguous_txt and "not attributed" in ambiguous_txt,
        ambiguous_txt))
    paged = get_callers(db_path, 'Legacy\\Reporter::uniqueReportName', offset=5)
    results.append(("possible callers only on the first page", paged.get("possible") is None,
                    repr(paged.get("possible"))))

    results.extend(_selftest_incremental_checks(src_dir))
    return results


def _selftest_incremental_checks(src_dir: str) -> List[Tuple[str, bool, str]]:
    """
    An in-place incremental update must leave exactly the index a full rebuild
    of the same tree produces: same symbols, same edges, same external flags.
    """
    import shutil
    import tempfile
    checks: List[Tuple[str, bool, str]] = []

    def snapshot(db: str) -> Tuple[List[tuple], List[tuple]]:
        c = sqlite3.connect(db)
        syms = sorted(c.execute(
            "SELECT fqn, type, file, line_start, line_end, signature, "
            "COALESCE(return_type, '') FROM symbols"))
        edges = sorted(c.execute(
            "SELECT from_fqn, COALESCE(to_fqn, ''), edge_type, file, line, is_external, "
            "COALESCE(callee_name, '') FROM edges"))
        c.close()
        return syms, edges

    with tempfile.TemporaryDirectory(prefix='cgm-incr-') as tmp:
        work = os.path.join(tmp, 'src')
        shutil.copytree(src_dir, work)
        db = os.path.join(tmp, 'inc.sqlite')
        _selftest_build_index(work, db)
        stamp = datetime.now(timezone.utc).isoformat()

        res = incremental_update(db, work, collect_php_files(work, []), stamp, 1, verbose=False)
        checks.append(("incremental: unchanged tree is a no-op",
                       res.parse is None and not res.changed and res.unchanged == len(SELFTEST_FIXTURE), repr(res)))

        later = time.time() + 5
        os.utime(os.path.join(work, 'support.php'), (later, later))
        res = incremental_update(db, work, collect_php_files(work, []), stamp, 1, verbose=False)
        checks.append(("incremental: touched but identical file is re-hashed, not re-parsed",
                       res.parse is None and res.rehashed == 1, repr(res)))

        # Change one file, delete one, add one that defines a class other files
        # already call -- so an edge elsewhere must stop being external.
        with open(os.path.join(work, 'legacy.php'), 'a', encoding='utf-8') as fp:
            fp.write("\nfunction later() { return \\Legacy\\Base::create(); }\n")
        os.remove(os.path.join(work, 'oddlines.php'))
        with open(os.path.join(work, 'outside.php'), 'w', encoding='utf-8') as fp:
            fp.write("<?php\nnamespace App;\nclass Outside { public static function helper() {} }\n")
        res = incremental_update(db, work, collect_php_files(work, []), stamp, 1, verbose=False)
        checks.append(("incremental: only changed, removed and new files processed",
                       res.changed == ['legacy.php', 'oddlines.php', 'outside.php']
                       and res.removed == ['oddlines.php'], repr(res.changed)))

        full = os.path.join(tmp, 'full.sqlite')
        _selftest_build_index(work, full)
        inc_s, inc_e = snapshot(db)
        full_s, full_e = snapshot(full)
        checks.append(("incremental: symbols identical to a full rebuild", inc_s == full_s,
                       f"{len(inc_s)} vs {len(full_s)} symbols"))
        checks.append(("incremental: edges and external flags identical to a full rebuild",
                       inc_e == full_e,
                       f"only incremental: {sorted(set(inc_e) - set(full_e))[:3]}; "
                       f"only full: {sorted(set(full_e) - set(inc_e))[:3]}"))
    return checks

# JS/TS/Vue fixture, indexed apart from the PHP one so its counts stay put.
SELFTEST_JS_FIXTURE: Dict[str, str] = {
    'package.json': '{}\n',
    'tsconfig.json': '{\n  // comments and trailing commas are allowed here\n'
                     '  "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["./src/*"], }, }\n}\n',
    'src/utils/date.ts': (
        "/** Formats a date. */\n"
        "export function formatDate(d: Date): string { return d.toISOString() }\n"
        "export const pad = (n: number) => String(n).padStart(2, '0')\n"
        "function hidden() { return 1 }\n"
        "export default function main() { hidden(); return formatDate(new Date()) }\n"),
    'src/utils/index.ts': "export * from './date'\nexport { default as mainDate } from './date'\n",
    'src/models/base.ts': (
        "export abstract class Base {\n"
        "  save(): void { this.validate() }\n"
        "  validate(): void {}\n"
        "}\n"),
    'src/models/user.ts': (
        "import { Base } from '@/models/base'\n"
        "import axios from 'axios'\n"
        "export class User extends Base {\n"
        "  private name = ''\n"
        "  load() { this.save(); axios.get('/u'); super.save(); this.missing() }\n"
        "  static make() { return new User() }\n"
        "}\n"),
    'src/app.js': (
        "import { formatDate, mainDate } from './utils'\n"
        "import * as dates from '@/utils/date'\n"
        "import { User } from './models/user'\n"
        "const api = {\n"
        "  get(url) { return fetch(url) },\n"
        "  list() { return this.get('/list') },\n"
        "}\n"
        "export function start(x) {\n"
        "  formatDate(new Date()); dates.pad(3); mainDate(); api.list(); User.make()\n"
        "  x.save(); console.log('hi'); unknownFn(); dates.later()\n"
        "  setTimeout(function () { this.nope() }, 1)\n"
        "}\n"
        "start()\n"),
    'src/Comp.vue': (
        "<template>\n"
        "  <div @click=\"go\">{{ title }}</div>\n"
        "</template>\n"
        "\n"
        "<script setup lang=\"ts\">\n"
        "import { formatDate } from '@/utils/date'\n"
        "function go() { formatDate(new Date()) }\n"
        "</script>\n"),
    'src/Options.vue': (
        "<template>\n"
        "  <div :class=\"{ on: isOn() }\" @click=\"submit\" @keyup.enter=\"submit(1)\">\n"
        "    <!-- <Card @click=\"never()\"/> -->\n"
        "    <Card v-for=\"(c, i) in cards()\" :key=\"i\" :c=\"c\" @pick=\"pick\" />\n"
        "    <MyItem/><router-link to=\"/\">x</router-link><transition>t</transition>\n"
        "    <span v-if=\"ready\">{{ format(total) }}</span>\n"
        "  </div>\n"
        "</template>\n"
        "\n"
        "<script>\n"
        "import Card from './Comp.vue'\n"
        "import Item from './Item.vue'\n"
        "import { formatDate } from '@/utils/date'\n"
        "export default {\n"
        "  components: { Card, MyItem: Item },\n"
        "  data() { return { ready: false } },\n"
        "  computed: {\n"
        "    total() { return this.cards().length },\n"
        "    full: { get() { return this.isOn() }, set(v) {} },\n"
        "  },\n"
        "  methods: {\n"
        "    submit(n) { this.pick(); formatDate(new Date()) },\n"
        "    pick() {},\n"
        "    isOn() { return true },\n"
        "    cards() { return [] },\n"
        "    format(x) { return x },\n"
        "  },\n"
        "  mounted() { this.submit() },\n"
        "}\n"
        "</script>\n"),
    'src/Item.vue': (
        "<script setup>\n"
        "const props = defineProps({ a: String })\n"
        "function hello() {}\n"
        "</script>\n"
        "<template><b @click=\"hello\">{{ props.a }}</b></template>\n"),
    'src/types.d.ts': "declare function ambient(): void\n",
    'src/bundle.js': 'var a=function(){return 1};' * 1000 + '\n',
    'public/vendor.js': "function vendored() {}\n",
    'svc.php': "<?php\nclass PhpSvc { public function save() {} }\nfunction usesSvc($x) { $x->save(); }\n",
}

SELFTEST_JS_CHECKS: List[Tuple[str, str, Any]] = [
    ("js: modules, functions, classes, methods and object-literal methods as symbols",
     "SELECT group_concat(fqn || '/' || type, ' ') FROM (SELECT fqn, type FROM symbols "
     "WHERE file IN ('src/utils/date.ts', 'src/app.js') ORDER BY id)",
     'file:src/app.js/file src/app.js:api/constant src/app.js:api::get/method '
     'src/app.js:api::list/method src/app.js:start/function file:src/utils/date.ts/file '
     'src/utils/date.ts:formatDate/function src/utils/date.ts:pad/function '
     'src/utils/date.ts:hidden/function src/utils/date.ts:main/function'),
    ("js: TS class, abstract flag, static method and docblock",
     "SELECT group_concat(fqn || '/' || is_abstract || is_static || '/' || coalesce(parent_class, '-'), ' ') "
     "FROM (SELECT * FROM symbols WHERE file LIKE 'src/models/%' AND type != 'file' ORDER BY id)",
     'src/models/base.ts:Base/10/- src/models/base.ts:Base::save/00/src/models/base.ts:Base '
     'src/models/base.ts:Base::validate/00/src/models/base.ts:Base src/models/user.ts:User/00/- '
     'src/models/user.ts:User::load/00/src/models/user.ts:User '
     'src/models/user.ts:User::make/01/src/models/user.ts:User'),
    ("js: docblock and signature recorded",
     "SELECT signature || ' | ' || docblock FROM symbols WHERE fqn='src/utils/date.ts:formatDate'",
     'function formatDate(d: Date): string | /** Formats a date. */'),
    ("js: .d.ts, minified bundles and public/ are not parsed; the bundle is still a scanned file",
     "SELECT (SELECT count(*) FROM files) || '/' || (SELECT count(*) FROM symbols WHERE file IN "
     "('src/types.d.ts', 'src/bundle.js', 'public/vendor.js'))", '10/0'),
    ("js: imports through relative paths, tsconfig paths, barrels; npm packages external",
     "SELECT group_concat(from_fqn || '>' || to_fqn || '/' || is_external, ' ') FROM (SELECT * FROM edges "
     "WHERE edge_type='INCLUDES' AND file IN ('src/app.js', 'src/models/user.ts') ORDER BY id)",
     'file:src/app.js>file:src/utils/index.ts/0 file:src/app.js>file:src/utils/date.ts/0 '
     'file:src/app.js>file:src/models/user.ts/0 file:src/models/user.ts>file:src/models/base.ts/0 '
     'file:src/models/user.ts>npm:axios/1'),
    ("js: calls through named, namespace and re-exported default imports; object `this`; "
     "static method; globals external; a missing export stays external; unknowns unresolved",
     "SELECT group_concat(coalesce(to_fqn, edge_type || ':' || coalesce(callee_name, '')) || '/' || is_external, ' ') "
     "FROM (SELECT * FROM edges WHERE from_fqn IN ('src/app.js:start', 'src/app.js:api::list') ORDER BY id)",
     'src/app.js:api::get/0 src/utils/date.ts:formatDate/0 js:Date/1 src/utils/date.ts:pad/0 '
     'src/utils/date.ts:main/0 src/app.js:api::list/0 src/models/user.ts:User::make/0 '
     'DYNAMIC_UNRESOLVED:save/0 js:console::log/1 DYNAMIC_UNRESOLVED:/0 src/utils/date.ts:later/1 '
     'js:setTimeout/1 DYNAMIC_UNRESOLVED:nope/0'),
    ("js: extends across modules; this./super. reach the inherited method; missing ones unresolved; "
     "a package import's member is external; new reaches the class",
     "SELECT group_concat(edge_type || '>' || coalesce(to_fqn, callee_name) || '/' || is_external, ' ') "
     "FROM (SELECT * FROM edges WHERE from_fqn LIKE 'src/models/user.ts:User%' ORDER BY id)",
     'EXTENDS>src/models/base.ts:Base/0 CALLS>src/models/base.ts:Base::save/0 '
     'CALLS>npm:axios:default::get/1 CALLS>src/models/base.ts:Base::save/0 '
     'DYNAMIC_UNRESOLVED>missing/0 CALLS>src/models/user.ts:User/0'),
    ("js: a Vue SFC's <script setup> is parsed in place, lines as in the file",
     "SELECT group_concat(from_fqn || ':' || line || '>' || to_fqn, ' ') FROM (SELECT * FROM edges "
     "WHERE file='src/Comp.vue' AND edge_type='CALLS' AND is_external=0 ORDER BY id)",
     'src/Comp.vue:go:7>src/utils/date.ts:formatDate file:src/Comp.vue:2>src/Comp.vue:go'),
    ("vue: Options API hooks, data(), methods and computed members are methods of the default export",
     "SELECT group_concat(substr(fqn, 26) || ':' || line_start, ' ') FROM (SELECT * FROM symbols "
     "WHERE parent_class='src/Options.vue:default' ORDER BY id)",
     'data:16 total:18 full:19 submit:22 pick:23 isOn:24 cards:25 format:26 mounted:28'),
    ("vue: this.m() inside Options API members reaches the sibling member",
     "SELECT group_concat(substr(from_fqn, 26) || '>' || substr(to_fqn, 26), ' ') FROM (SELECT * FROM edges "
     "WHERE from_fqn LIKE 'src/Options.vue:default::%' AND to_fqn LIKE 'src/Options.vue:%' ORDER BY id)",
     'total>cards full>isOn submit>pick mounted>submit'),
    ("vue: template expressions, handler names and component tags (imports, components: aliases); "
     "comments and built-ins skipped, unknown tags unresolved; lines as in the file",
     "SELECT group_concat(line || '=' || coalesce(to_fqn, raw_expression), ' ') FROM (SELECT * FROM edges "
     "WHERE from_fqn='file:src/Options.vue' AND edge_type != 'INCLUDES' OR (from_fqn='file:src/Options.vue' "
     "AND raw_expression LIKE '<%') ORDER BY id)",
     '2=src/Options.vue:default::isOn 2=src/Options.vue:default::submit 4=src/Options.vue:default::cards '
     '6=src/Options.vue:default::format 2=src/Options.vue:default::submit 4=src/Options.vue:default::pick '
     '4=file:src/Comp.vue 5=file:src/Item.vue 5=<router-link>'),
    ("vue: <script setup> macros are Vue's, a handler names a local function",
     "SELECT group_concat(line || '=' || to_fqn || '/' || is_external, ' ') FROM (SELECT * FROM edges "
     "WHERE file='src/Item.vue' ORDER BY id)",
     '2=npm:vue:defineProps/1 5=src/Item.vue:hello/0'),
    ("js: module-level calls come from the file symbol",
     "SELECT to_fqn FROM edges WHERE from_fqn='file:src/app.js' AND edge_type='CALLS'", 'src/app.js:start'),
]


# Nuxt app fixture: auto-imported composables, utils, stores, components, server utils.
SELFTEST_NUXT_FIXTURE: Dict[str, str] = {
    'package.json': '{}\n',
    'nuxt.config.ts': (
        "export default defineNuxtConfig({\n"
        "  modules: ['@pinia/nuxt', ['@nuxtjs/i18n', { locales: ['en'] }], '@vueuse/nuxt'],\n"
        "  // components: ['~/nope'],\n"
        "  primevue: { components: { include: ['Button'] } },\n"
        "  components: [{ path: '~/components', prefix: '' }],\n"
        "})\n"),
    'app/app.vue': "<template><NuxtLayout><NuxtPage/></NuxtLayout></template>\n",
    'app/composables/useApi.ts': (
        "export const useApi = () => apiFetch('/x')\n"
        "export function apiFetch(u: string) { return $fetch(u) }\n"),
    'app/composables/sub/index.ts': "export default function () { return 1 }\n",
    'app/composables/sub/deep.ts': "export function deep() {}\n",
    'app/utils/format-date.ts': "export default (d: Date) => d.toISOString()\n",
    'app/utils/a.ts': "export function twice() {}\n",
    'app/utils/b.ts': "export function twice() {}\n",
    'app/stores/cart.ts': "export const useCartStore = defineStore('cart', {})\n",
    'app/components/base/BaseButton.vue': "<template><button/></template>\n",
    'app/components/news/Card.vue': "<template><i/></template>\n",
    'app/components/news/index.vue': "<template><i/></template>\n",
    'app/components/Thing.client.vue': "<template><i/></template>\n",
    'app/pages/index.vue': (
        "<template>\n"
        "  <BaseButton @click=\"go\"/><NewsCard/><LazyNewsCard/><news-card/><Thing/><News/>\n"
        "  <NuxtLink to=\"/\"/><Button/><Missing/>\n"
        "  {{ t('x') }} {{ formatDate(now) }}\n"
        "</template>\n"
        "<script setup lang=\"ts\">\n"
        "import { apiFetch } from '~/composables/useApi'\n"
        "const { t } = useI18n()\n"
        "const now = ref(new Date())\n"
        "function go() {\n"
        "  useApi(); sub(); deep(); useMouse(); unknownThing(); twice(); slug('a')\n"
        "  useCartStore(); apiFetch('/y'); db()\n"
        "}\n"
        "</script>\n"),
    'server/utils/db.ts': "export function db() { return useStorage('x') }\n",
    'server/api/hello.get.ts': (
        "export default defineEventHandler(() => { db(); useApi(); slug('b'); return getQuery() })\n"),
    'shared/utils/slug.ts': "export function slug(s: string) { return s }\n",
    # what a composable or a store returns.
    'app/composables/useFormat.js': (
        "export const useFormat = () => {\n"
        "  const money = (v) => slug(v)\n"
        "  function fmt(v) { return String(v) }\n"
        "  const hidden = () => 1\n"
        "  return { money, fmtAlias: fmt, inline: () => hidden(), go() { this.money(1) } }\n"
        "}\n"),
    'app/stores/todo.ts': (
        "export const useTodoStore = defineStore('todo', {\n"
        "  state: () => ({ items: [] }),\n"
        "  getters: { count: (s) => s.items.length },\n"
        "  actions: { add() { this.save() }, save() {} },\n"
        "})\n"),
    'app/stores/user.ts': (
        "export const useUserStore = defineStore('user', () => {\n"
        "  const name = ref('')\n"
        "  function rename(n) { name.value = slug(n) }\n"
        "  return { name, rename }\n"
        "})\n"),
    'app/pages/f14.vue': (
        "<template>{{ money(1) }} {{ q.trim() }}</template>\n"
        "<script setup>\n"
        "const { money, missing } = useFormat()\n"
        "const todo = useTodoStore()\n"
        "const user = useUserStore()\n"
        "const lp = useLocalePath()\n"
        "const q = ref('')\n"
        "function run() {\n"
        "  todo.add(); user.rename('x'); lp('/'); useRouter().push('/'); missing(); user.nope()\n"
        "  const dup = useFormat(); dup.money()\n"
        "}\n"
        "function other() { const dup = 1 }\n"
        "</script>\n"),
    # Routes from file names.
    'app/pages/news/[slug].vue': (
        "<template><p /></template>\n"
        "<script setup>\n"
        "definePageMeta({ layout: 'x', middleware: ['auth', 'paid-only'] })\n"
        "</script>\n"),
    'app/pages/(shop)/cart/[[step]]/[...rest].vue': "<template><p /></template>\n",
    'app/pages/about.client.vue': "<template><p /></template>\n",
    'server/api/users/[id].ts': "export default defineEventHandler(() => 1)\n",
    'server/api/users/index.post.ts': "export default defineEventHandler(() => 2)\n",
    'server/routes/rss.xml.ts': "export default defineEventHandler(() => 3)\n",
    'server/middleware/log.ts': "export default defineEventHandler(() => {})\n",
    # HTTP calls -> backend routes.
    'scripts/x1.ts': (
        "declare const api: any\n"
        "export async function load(base: string, id: number, m: string) {\n"
        "  await $fetch('/api/hello')\n"
        "  await api.get<{ a: number }>('/hello?x=1')\n"
        "  api.post(`/users`, { name: 'x' })\n"
        "  useFetch(`${base}/api/users/${id}`, { method: 'DELETE' })\n"
        "  useFetch('/api/users', { method: m })\n"
        "  apiFetch('/api/users/42')\n"
        "  navigateTo('/api/hello')\n"
        "  $fetch('https://example.com/api/hello')\n"
        "  $fetch('/about')\n"
        "  api.put('/api/hello')\n"
        "}\n"),
    # Events: emit -> the parent's handler, through a parent that re-emits.
    'app/widgets/Leaf.vue': (
        "<template><b @click=\"$emit('pick-one', 1)\" /></template>\n"
        "<script setup>\n"
        "const emit = defineEmits(['saved', 'pickOne', 'lost'])\n"
        "function done() { emit('saved'); emit('lost'); emit(name) }\n"
        "</script>\n"),
    'app/widgets/Mid.vue': (
        "<template><Leaf @saved=\"v => emit('saved', v)\" @pick-one=\"onPick\" /></template>\n"
        "<script setup>\n"
        "import Leaf from './Leaf.vue'\n"
        "const emit = defineEmits(['saved'])\n"
        "function onPick() {}\n"
        "</script>\n"),
    'app/components/Opt.vue': (
        "<script>\n"
        "export default { methods: { go() { this.$emit('done') } } }\n"
        "</script>\n"),
    'app/pages/f15.vue': (
        "<template>\n"
        "  <Mid @saved=\"onSaved($event)\" />\n"
        "  <Leaf v-on:saved.once=\"n++\" @pickOne=\"money\" @lost=\"nope\" />\n"
        "  <Opt @done=\"finish\" />\n"
        "</template>\n"
        "<script setup>\n"
        "import Leaf from '../widgets/Leaf.vue'\n"
        "import Mid from '../widgets/Mid.vue'\n"
        "const { money } = useFormat()\n"
        "const n = ref(0)\n"
        "function onSaved(v) {}\n"
        "function finish() {}\n"
        "</script>\n"),
}

SELFTEST_NUXT_CHECKS: List[Tuple[str, str, Any]] = [
    ("nuxt: exports of composables/, utils/, stores/, shared/ and server/utils/ and components "
     "named after their path are auto-import bindings",
     "SELECT group_concat(substr(abstract, 7) || '>' || concrete, ' ') FROM (SELECT * FROM bindings "
     "WHERE kind='nuxt_import' ORDER BY abstract, concrete)",
     'app|apiFetch>app/composables/useApi.ts|apiFetch app|formatDate>app/utils/format-date.ts|default '
     'app|sub>app/composables/sub/index.ts|default app|twice>app/utils/a.ts|twice '
     'app|twice>app/utils/b.ts|twice app|useApi>app/composables/useApi.ts|useApi '
     'app|useCartStore>app/stores/cart.ts|useCartStore app|useFormat>app/composables/useFormat.js|useFormat '
     'app|useTodoStore>app/stores/todo.ts|useTodoStore app|useUserStore>app/stores/user.ts|useUserStore '
     'component|BaseButton>app/components/base/BaseButton.vue|default '
     'component|News>app/components/news/index.vue|default '
     'component|NewsCard>app/components/news/Card.vue|default '
     'component|Opt>app/components/Opt.vue|default '
     'component|Thing>app/components/Thing.client.vue|default server|db>server/utils/db.ts|db '
     'shared|slug>shared/utils/slug.ts|slug'),
    ("nuxt: undeclared calls reach the project's auto-imports, then Vue's, Nuxt's and modules'; "
     "a destructured composable result is the result's member; unknown and twice-exported "
     "names stay unresolved",
     "SELECT group_concat(coalesce(to_fqn, 'UNRESOLVED') || '/' || is_external, ' ') FROM "
     "(SELECT * FROM edges WHERE file='app/pages/index.vue' AND edge_type NOT IN ('INCLUDES', 'ROUTE') ORDER BY id)",
     'npm:@nuxtjs/i18n:useI18n/1 npm:vue:ref/1 js:Date/1 app/composables/useApi.ts:useApi/0 '
     'app/composables/sub/index.ts:default/0 UNRESOLVED/0 npm:@vueuse/core:useMouse/1 UNRESOLVED/0 '
     'UNRESOLVED/0 shared/utils/slug.ts:slug/0 app/stores/cart.ts:useCartStore/0 '
     'app/composables/useApi.ts:apiFetch/0 UNRESOLVED/0 npm:@nuxtjs/i18n:useI18n()::t/1 '
     'app/utils/format-date.ts:default/0 '
     'app/pages/index.vue:go/0 UNRESOLVED/0 UNRESOLVED/0'),
    ("nuxt: component tags reach components/ by Nuxt's names (Lazy, kebab-case, .client, index); "
     "Nuxt's and configured modules' components are external",
     "SELECT group_concat(raw_expression || '=' || coalesce(to_fqn, 'UNRESOLVED'), ' ') FROM "
     "(SELECT * FROM edges WHERE file IN ('app/pages/index.vue', 'app/app.vue') "
     "AND raw_expression LIKE '<%' ORDER BY id)",
     '<NuxtLayout>=npm:nuxt:NuxtLayout <NuxtPage>=npm:nuxt:NuxtPage '
     '<BaseButton>=file:app/components/base/BaseButton.vue <NewsCard>=file:app/components/news/Card.vue '
     '<LazyNewsCard>=file:app/components/news/Card.vue <news-card>=file:app/components/news/Card.vue '
     '<Thing>=file:app/components/Thing.client.vue <News>=file:app/components/news/index.vue '
     '<NuxtLink>=npm:nuxt:NuxtLink <Button>=UNRESOLVED <Missing>=UNRESOLVED'),
    ("call results: functions a composable returns, a setup store's returned functions and an option "
     "store's getters and actions are methods of the factory; their calls come from them; "
     "`this` in a returned object's method is that object",
     "SELECT (SELECT group_concat(substr(fqn, instr(fqn, ':') + 1) || ':' || line_start, ' ') FROM "
     "(SELECT * FROM symbols WHERE type='method' AND file IN ('app/composables/useFormat.js', "
     "'app/stores/todo.ts', 'app/stores/user.ts') ORDER BY id)) || ' | ' || (SELECT group_concat("
     "substr(from_fqn, instr(from_fqn, '::') + 2) || '>' || coalesce(to_fqn, 'UNRESOLVED'), ' ') FROM "
     "(SELECT * FROM edges WHERE from_fqn LIKE '%::%' AND file IN ('app/composables/useFormat.js', "
     "'app/stores/todo.ts', 'app/stores/user.ts') ORDER BY id))",
     'useFormat::money:2 useFormat::fmtAlias:3 useFormat::inline:5 useFormat::go:5 useTodoStore::count:3 '
     'useTodoStore::add:4 useTodoStore::save:4 useUserStore::rename:3 | money>shared/utils/slug.ts:slug '
     'fmtAlias>js:String inline>app/composables/useFormat.js:hidden go>app/composables/useFormat.js:useFormat::money '
     'add>app/stores/todo.ts:useTodoStore::save '
     'rename>shared/utils/slug.ts:slug'),
    ("call results: a member called on a local bound once from a call (or on the call itself) is the "
     "factory's member, or `<external>()::m`; a missing member, a twice-bound name and a "
     "reactive wrapper's member stay unresolved",
     "SELECT group_concat(raw_expression || '=' || coalesce(to_fqn, 'UNRESOLVED:' || callee_name), ' ') FROM "
     "(SELECT * FROM edges WHERE file='app/pages/f14.vue' AND edge_type != 'INCLUDES' AND "
     "raw_expression LIKE '%_._%' OR (file='app/pages/f14.vue' AND raw_expression IN ('lp(''/'')', "
     "'missing()', 'money(1)')) ORDER BY id)",
     "todo.add()=app/stores/todo.ts:useTodoStore::add user.rename('x')=app/stores/user.ts:useUserStore::rename "
     "lp('/')=npm:@nuxtjs/i18n:useLocalePath() useRouter().push('/')=npm:nuxt:useRouter()::push "
     "missing()=UNRESOLVED:missing user.nope()=UNRESOLVED:nope dup.money()=UNRESOLVED:money "
     "money(1)=app/composables/useFormat.js:useFormat::money q.trim()=UNRESOLVED:trim"),
    ("events: an emit reaches its parents' handlers (`$emit`, `this.$emit`, kebab or camel case, "
     "modifiers, any handler shape), through a parent that re-emits; the same event on another "
     "component, a handler without a target and a computed name add nothing",
     "SELECT group_concat(from_fqn || '>' || to_fqn, ' ') FROM (SELECT * FROM edges WHERE "
     "raw_expression LIKE '%emit(%' AND to_fqn NOT LIKE 'npm:%' AND to_fqn NOT LIKE 'js:%' ORDER BY id)",
     "app/components/Opt.vue:default::go>app/pages/f15.vue:finish "
     "app/widgets/Leaf.vue:done>app/pages/f15.vue:onSaved "
     "file:app/widgets/Leaf.vue>app/composables/useFormat.js:useFormat::money "
     "file:app/widgets/Leaf.vue>app/widgets/Mid.vue:onPick "
     "file:app/widgets/Mid.vue>app/pages/f15.vue:onSaved"),
    ("nuxt routes: pages are PAGE routes, server/api and server/routes take their method from "
     "the file name or are ANY; parameters use Laravel's form; groups, index and .client add "
     "nothing; middleware does not route; each reaches its file",
     "SELECT group_concat(substr(s.fqn, 7) || '>' || e.to_fqn, ' ') FROM (SELECT * FROM symbols "
     "WHERE type='route' ORDER BY id) s JOIN edges e ON e.from_fqn=s.fqn AND e.edge_type='ROUTE'",
     'PAGE /cart/{step?}/{rest*}>file:app/pages/(shop)/cart/[[step]]/[...rest].vue '
     'PAGE /about>file:app/pages/about.client.vue '
     'PAGE /f14>file:app/pages/f14.vue PAGE /f15>file:app/pages/f15.vue '
     'PAGE />file:app/pages/index.vue PAGE /news/{slug}>file:app/pages/news/[slug].vue '
     'GET /api/hello>file:server/api/hello.get.ts ANY /api/users/{id}>file:server/api/users/[id].ts '
     'POST /api/users>file:server/api/users/index.post.ts ANY /rss.xml>file:server/routes/rss.xml.ts'),
    ("http: an HTTP call with a literal or template path reaches the route with its verb "
     "(from the member, `method:`, GET by default, any for a computed method), the route may "
     "carry the client's base prefix; a literal for a parameter, navigation, an absolute URL, "
     "a page and a wrong verb reach nothing",
     "SELECT group_concat(line || '>' || substr(to_fqn, 7), ' ') FROM (SELECT * FROM edges "
     "WHERE file='scripts/x1.ts' AND edge_type='ROUTE' ORDER BY id)",
     '3>GET /api/hello 4>GET /api/hello 5>POST /api/users 6>ANY /api/users/{id} '
     '7>POST /api/users'),
    ("nuxt routes: a page's definePageMeta middleware is in its signature",
     "SELECT signature FROM symbols WHERE fqn='route:PAGE /news/{slug}'",
     'PAGE /news/{slug} middleware=auth,paid-only -> app/pages/news/[slug].vue'),
    ("nuxt: server/ sees server/utils and shared/, h3 and Nitro; not the app's composables",
     "SELECT group_concat(coalesce(to_fqn, 'UNRESOLVED') || '/' || is_external, ' ') FROM "
     "(SELECT * FROM edges WHERE file IN ('server/api/hello.get.ts', 'server/utils/db.ts') "
     "AND edge_type != 'ROUTE' ORDER BY id)",
     'npm:h3:defineEventHandler/1 server/utils/db.ts:db/0 UNRESOLVED/0 shared/utils/slug.ts:slug/0 '
     'npm:h3:getQuery/1 npm:nitropack:useStorage/1'),
]

def _selftest_js_checks() -> List[Tuple[str, bool, str]]:
    """The JS/TS/Vue extractor and resolver on their own fixture, and --incremental on it."""
    import tempfile
    results: List[Tuple[str, bool, str]] = []
    if not js_grammars_available():
        return [("js: tree-sitter-javascript and tree-sitter-typescript are installed", False,
                 "pip install tree-sitter-javascript tree-sitter-typescript")]
    with tempfile.TemporaryDirectory(prefix='cgm-selftest-js-') as tmp:
        src = os.path.join(tmp, 'src')
        for name, content in SELFTEST_JS_FIXTURE.items():
            path = os.path.join(src, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as fp:
                fp.write(content)
        db = os.path.join(tmp, 'js.sqlite')
        _selftest_build_index(src, db)
        conn = sqlite3.connect(db)
        for desc, sql, expected in SELFTEST_JS_CHECKS:
            try:
                row = conn.execute(sql).fetchone()
                actual = row[0] if row else None
            except Exception as e:
                actual = f"<error: {e}>"
            results.append((desc, actual == expected, f"expected {expected!r}, got {actual!r}"))
        conn.close()

        js_maybe = get_possible_callers(db, 'src/models/base.ts:Base::save')
        php_maybe = get_possible_callers(db, 'PhpSvc::save')
        results.append((
            "js: possible callers stay within the method's language",
            bool(js_maybe and php_maybe) and [e['file'] for e in js_maybe['edges']] == ['src/app.js']
            and [e['file'] for e in php_maybe['edges']] == ['svc.php']
            and js_maybe['declared_in'] == php_maybe['declared_in'] == 1,
            f"js={js_maybe} php={php_maybe}"))

        # An export that appears later flips the untouched importer's edge, like a PHP class.
        with open(os.path.join(src, 'src/utils/date.ts'), 'a', encoding='utf-8') as fp:
            fp.write("export function later() {}\n")
        stamp = datetime.now(timezone.utc).isoformat()
        incremental_update(db, src, collect_php_files(src, []), stamp, 1, verbose=False)
        full = os.path.join(tmp, 'full.sqlite')
        _selftest_build_index(src, full)
        snap = lambda d: sorted(sqlite3.connect(d).execute(
            "SELECT from_fqn, COALESCE(to_fqn, ''), edge_type, file, line, is_external, "
            "COALESCE(callee_name, '') FROM edges"))
        inc, fl = snap(db), snap(full)
        results.append((
            "js: --incremental after a new export equals a full rebuild",
            inc == fl and ('src/app.js:start', 'src/utils/date.ts:later', 'CALLS', 'src/app.js',
                           10, 0, '') in inc,
            f"only incremental: {sorted(set(inc) - set(fl))[:3]}; only full: {sorted(set(fl) - set(inc))[:3]}"))

        nuxt = os.path.join(tmp, 'nuxt')
        for name, content in SELFTEST_NUXT_FIXTURE.items():
            path = os.path.join(nuxt, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as fp:
                fp.write(content)
        db = os.path.join(tmp, 'nuxt.sqlite')
        _selftest_build_index(nuxt, db)
        conn = sqlite3.connect(db)
        for desc, sql, expected in SELFTEST_NUXT_CHECKS:
            try:
                row = conn.execute(sql).fetchone()
                actual = row[0] if row else None
            except Exception as e:
                actual = f"<error: {e}>"
            results.append((desc, actual == expected, f"expected {expected!r}, got {actual!r}"))
        conn.close()

        # Only the page changes: its auto-imports come from the untouched files' bindings.
        with open(os.path.join(nuxt, 'app/pages/index.vue'), 'a', encoding='utf-8') as fp:
            fp.write("<script>\nuseApi(); formatDate(new Date())\n</script>\n")
        incremental_update(db, nuxt, collect_php_files(nuxt, []), stamp, 1, verbose=False)
        full = os.path.join(tmp, 'nuxt-full.sqlite')
        _selftest_build_index(nuxt, full)
        inc, fl = snap(db), snap(full)
        results.append((
            "nuxt: --incremental after editing a page equals a full rebuild",
            inc == fl and ('file:app/pages/index.vue', 'app/composables/useApi.ts:useApi', 'CALLS',
                           'app/pages/index.vue', 16, 0, '') in inc,
            f"only incremental: {sorted(set(inc) - set(fl))[:3]}; only full: {sorted(set(fl) - set(inc))[:3]}"))

        ext = os.path.join(tmp, 'ext')
        for name, content in SELFTEST_EXT_FIXTURE.items():
            path = os.path.join(ext, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as fp:
                fp.write(content)
        db = os.path.join(tmp, 'ext.sqlite')
        _selftest_build_index(ext, db)
        conn = sqlite3.connect(db)
        for desc, sql, expected in SELFTEST_EXT_CHECKS:
            try:
                row = conn.execute(sql).fetchone()
                actual = row[0] if row else None
            except Exception as e:
                actual = f"<error: {e}>"
            results.append((desc, actual == expected, f"expected {expected!r}, got {actual!r}"))
        conn.close()

        forms = os.path.join(tmp, 'forms')
        for name, content in SELFTEST_FORM_FIXTURE.items():
            path = os.path.join(forms, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as fp:
                fp.write(content)
        db = os.path.join(tmp, 'forms.sqlite')
        _selftest_build_index(forms, db)
        conn = sqlite3.connect(db)
        for desc, sql, expected in SELFTEST_FORM_CHECKS:
            try:
                row = conn.execute(sql).fetchone()
                actual = row[0] if row else None
            except Exception as e:
                actual = f"<error: {e}>"
            results.append((desc, actual == expected, f"expected {expected!r}, got {actual!r}"))
        conn.close()
    return results


# Form events -- a template's `doAjax({source: 'form', event})` reaches the
# handleRequest (and on<Event>) of the forms whose getTemplate() loads it.
SELFTEST_FORM_FIXTURE: Dict[str, str] = {
    'lib/Form.php': (
        "<?php\n"
        "class Template { function __construct($n) {} }\n"
        "class Form {\n"
        "    function getTemplate($name = null) {\n"
        "        if (!$name) { $name = get_class($this); }\n"
        "        return new Template($name);\n"
        "    }\n"
        "    function handleRequest($event) {}\n"
        "}\n"
        "abstract class EventForm extends Form {\n"
        "    function handleRequest($event) {\n"
        "        parent::handleRequest($event);\n"
        "        $h = 'on' . ucfirst($event);\n"
        "        if (method_exists($this, $h)) { $this->$h(); }\n"
        "    }\n"
        "}\n"
        "class OrderForm extends EventForm { function onSave() {} }\n"
        "class ListForm extends Form {\n"
        "    function getTemplate($name = 'BaseList') { return parent::getTemplate($name); }\n"
        "    function handleRequest($event) {}\n"
        "}\n"
        "class CityList extends ListForm {}\n"
        "class PathForm extends Form {\n"
        "    function getTemplate($name = null) { return parent::getTemplate('sub/' . get_class($this)); }\n"
        "}\n"
        "class PropForm extends Form {\n"
        "    protected $templateName = '/sub/Prop.js';\n"
        "    function getTemplate($name = null) { return parent::getTemplate($this->templateName); }\n"
        "}\n"),
    'templates/OrderForm.js': (
        "function save() { doAjax({ source: 'form', id: $id$, event: 'Save' }); }\n"
        "doAjax({ source: 'form', id: $id$, event: 'Close', widget: 'w' });\n"
        "doAjax({ source: 'application', event: 'noop' });\n"
        "//T:{shared:common/Shared}\n"),
    'templates/common/Shared.js': "doAjax({ source: 'form', id: $id$, event: 'Pick' });\n",
    'templates/BaseList.js': "doAjax({ source: 'form', id: $id$, event: 'Find' });\n",
    'templates/sub/PathForm.js': "doAjax({ source: 'form', id: $id$, event: 'Go' });\n",
    'templates/sub/Prop.js': "doAjax({ source: 'form', id: $id$, event: 'Go' });\n",
    'templates/Orphan.js': "doAjax({ source: 'form', id: $id$, event: 'Go' });\n",
}

SELFTEST_FORM_CHECKS: List[Tuple[str, str, Any]] = [
    ("forms: form events reach handleRequest of the forms loading the template (class name, "
     "parameter default, inherited, 'dir/' . get_class, a property, //T: includes) and on<Event>; "
     "widget and non-form requests and orphan templates make none",
     "SELECT group_concat(file || ':' || line || '>' || to_fqn, ' ') FROM (SELECT * FROM edges "
     "WHERE file LIKE 'templates/%' AND to_fqn LIKE '%::%' ORDER BY file, line, id)",
     'templates/BaseList.js:1>ListForm::handleRequest '
     'templates/OrderForm.js:1>EventForm::handleRequest templates/OrderForm.js:1>OrderForm::onSave '
     'templates/common/Shared.js:1>EventForm::handleRequest '
     'templates/sub/PathForm.js:1>Form::handleRequest templates/sub/Prop.js:1>Form::handleRequest'),
    ("forms: getTemplate() and handleRequest() dispatch are bindings",
     "SELECT group_concat(kind || ':' || abstract || '=' || concrete, ' ') FROM (SELECT * FROM "
     "bindings WHERE kind IN ('event_method', 'tpl_include') ORDER BY kind, abstract)",
     'event_method:EventForm=on tpl_include:common/Shared=OrderForm'),
]


# classic scripts (globals shared between files), nested functions, ExtJS classes.
SELFTEST_EXT_FIXTURE: Dict[str, str] = {
    'js/main.js': (
        "function doAjax(request) { return Ext.Ajax.request({ params: request }) }\n"
        "var Utils = { fmt: function (v) { return String(v) } };\n"
        "function twice() {}\n"),
    'js/other.js': "function twice() {}\n",
    'js/defines.js': (
        "Ext.define('App.Base', {\n"
        "    extend: 'Ext.panel.Panel',\n"
        "    alias: 'widget.appbase',\n"
        "    requires: ['Ext.util.KeyNav'],\n"
        "    statics: { make: function () { return 1 } },\n"
        "    initComponent: function () {\n"
        "        var me = this;\n"
        "        me.callParent(arguments);\n"
        "        this.helper();\n"
        "    },\n"
        "    helper: function () { Utils.fmt(1) },\n"
        "    listeners: { show: function () { this.helper() } }\n"
        "});\n"
        "Ext.define('App.Child', {\n"
        "    extend: 'App.Base',\n"
        "    initComponent: function () { this.callParent(); this.getForm(); }\n"
        "});\n"),
    'js/tpl.js': (
        "(function () {\n"
        "    function refresh() { doAjax({ event: 'x' }); twice() }\n"
        "    var act = function () { refresh() };\n"
        "    var win = Ext.create('App.Child', { items: [{ xtype: 'appbase' }, { xtype: 'textfield' }] });\n"
        "    Ext.getCmp('id').show();\n"
        "    Ext.Msg.alert('a', 'b');\n"
        "    new Ext.data.Store({});\n"
        "    App.Base.make();\n"
        "    Ext.create('Ext.window.Window', {});\n"
        "    act(); unknownThing();\n"
        "})();\n"),
}

_EXT_EDGES = ("SELECT group_concat(from_fqn || '>' || coalesce(to_fqn, '?') || '/' || edge_type "
              "|| is_external, ' ') FROM (SELECT * FROM edges WHERE file = '{}' ORDER BY line, id)")
SELFTEST_EXT_CHECKS: List[Tuple[str, str, Any]] = [
    ("classic js: Ext.define classes, their methods (statics static) and nested functions are symbols",
     "SELECT group_concat(fqn || '/' || type || is_static, ' ') FROM (SELECT * FROM symbols "
     "WHERE file IN ('js/defines.js', 'js/tpl.js') AND type != 'file' ORDER BY id)",
     'js/defines.js:App.Base/class0 js/defines.js:App.Base::make/method1 '
     'js/defines.js:App.Base::initComponent/method0 js/defines.js:App.Base::helper/method0 '
     'js/defines.js:App.Child/class0 js/defines.js:App.Child::initComponent/method0 '
     'js/tpl.js:refresh/function0 js/tpl.js:act/function0'),
    ("classic js: extend reaches the project's class or ExtJS's; callParent (also through `me`) is the "
     "parent's method; this. climbs to ExtJS; a script's global object; listeners walk as the class",
     _EXT_EDGES.format('js/defines.js'),
     'file:js/defines.js>js:Ext::define/CALLS1 '
     'js/defines.js:App.Base>js:Ext.panel.Panel/EXTENDS1 '
     'js/defines.js:App.Base::initComponent>js:Ext.panel.Panel::initComponent/CALLS1 '
     'js/defines.js:App.Base::initComponent>js/defines.js:App.Base::helper/CALLS0 '
     'js/defines.js:App.Base::helper>js/main.js:Utils::fmt/CALLS0 '
     'js/defines.js:App.Base>js/defines.js:App.Base::helper/CALLS0 '
     'file:js/defines.js>js:Ext::define/CALLS1 '
     'js/defines.js:App.Child>js/defines.js:App.Base/EXTENDS0 '
     'js/defines.js:App.Child::initComponent>js/defines.js:App.Base::initComponent/CALLS0 '
     'js/defines.js:App.Child::initComponent>js:Ext.panel.Panel::getForm/CALLS1'),
    ("classic js: nested functions, another script's global (not one two scripts declare), Ext.create "
     "and new by class name, xtype by alias (ExtJS's own dropped), Ext's API external",
     _EXT_EDGES.format('js/tpl.js'),
     'file:js/tpl.js>?/DYNAMIC_UNRESOLVED0 js/tpl.js:refresh>js/main.js:doAjax/CALLS0 js/tpl.js:refresh>?/DYNAMIC_UNRESOLVED0 '
     'js/tpl.js:act>js/tpl.js:refresh/CALLS0 '
     'file:js/tpl.js>js/defines.js:App.Child/CALLS0 file:js/tpl.js>js/defines.js:App.Base/INCLUDES0 '
     'file:js/tpl.js>?/DYNAMIC_UNRESOLVED0 file:js/tpl.js>js:Ext::getCmp/CALLS1 '
     'file:js/tpl.js>js:Ext.Msg::alert/CALLS1 file:js/tpl.js>js:Ext.data.Store/CALLS1 '
     'file:js/tpl.js>js/defines.js:App.Base::make/CALLS0 '
     'file:js/tpl.js>js:Ext.window.Window/CALLS1 file:js/tpl.js>js/tpl.js:act/CALLS0 '
     'file:js/tpl.js>?/DYNAMIC_UNRESOLVED0'),
]


# ==============================================================================
# Main CLI Entry Point
# ==============================================================================

def main():
    parser = argparse.ArgumentParser(
        prog='cgm.py',
        description='PHP Code-Graph Memory (cgm) - Standalone PHP Code Intelligence Index'
    )
    parser.add_argument('--version', action='version',
                        version=f"cgm {__version__} (index format {INDEX_FORMAT})")
    subparsers = parser.add_subparsers(dest='command', required=True)

    # index <project_name> <root_path>
    parser_index = subparsers.add_parser('index', help='Index a PHP project folder')
    parser_index.add_argument('project', help='Project name')
    parser_index.add_argument('path', help='Path to PHP project folder to index')
    parser_index.add_argument('--jobs', '-j', type=int, default=None,
        help='Worker processes for parsing (default: min(cpu_count, 8); 1 = single process)')
    parser_index.add_argument('--exclude', action='append', default=None, metavar='PATTERN',
        help='fnmatch pattern to skip (repeatable), e.g. --exclude vendor --exclude "*.stub.php". '
             'A .cgmignore file in the project root is also honoured.')
    parser_index.add_argument('--incremental', action='store_true',
        help='Reuse symbols and edges of files whose content hash is unchanged')

    # list
    subparsers.add_parser('list', help='List all registered projects')

    # status <project_name>
    parser_status = subparsers.add_parser('status', help='Show detailed index status of a project')
    parser_status.add_argument('project', help='Project name')

    # find <query> [--project <name>]
    parser_find = subparsers.add_parser('find', help='Find symbols by name or partial name')
    parser_find.add_argument('query', help='Symbol name or partial query')
    parser_find.add_argument('--project', default=None, help='Project name (optional if only one project is registered)')
    parser_find.add_argument('--limit', type=int, default=None,
        help='Max rows to return (default: {}; 0 = no cap)'.format(DEFAULT_FIND_LIMIT))
    parser_find.add_argument('--offset', type=int, default=0, help='Row offset for paging (default: 0)')
    parser_find.add_argument('--type', action='append', default=None, dest='types',
        choices=SYMBOL_TYPES, metavar='KIND',
        help='Restrict to a symbol kind (repeatable): ' + ' | '.join(SYMBOL_TYPES))

    # file <path> [--project <name>]
    parser_file = subparsers.add_parser('file', help='List every symbol declared in a file')
    parser_file.add_argument('path', help='Relative path (or a fragment such as a basename)')
    parser_file.add_argument('--project', default=None, help='Project name (optional if only one project is registered)')
    parser_file.add_argument('--limit', type=int, default=None,
        help='Max rows to return (default: {}; 0 = no cap)'.format(DEFAULT_FIND_LIMIT))
    parser_file.add_argument('--offset', type=int, default=0, help='Row offset for paging (default: 0)')

    # impl <fqn> [--project <name>]
    parser_impl = subparsers.add_parser('impl',
        help='List types that extend, implement or use a class/interface/trait')
    parser_impl.add_argument('fqn', help='Fully qualified type name')
    parser_impl.add_argument('--project', default=None, help='Project name (optional if only one project is registered)')
    parser_impl.add_argument('--limit', type=int, default=None,
        help='Max rows to return (default: {}; 0 = no cap)'.format(DEFAULT_EDGE_LIMIT))
    parser_impl.add_argument('--offset', type=int, default=0, help='Row offset for paging (default: 0)')

    # uses <fqn> [--project <name>]
    parser_uses = subparsers.add_parser('uses',
        help='List types a class extends, implements or uses')
    parser_uses.add_argument('fqn', help='Fully qualified type name')
    parser_uses.add_argument('--project', default=None, help='Project name (optional if only one project is registered)')
    parser_uses.add_argument('--limit', type=int, default=None,
        help='Max rows to return (default: {}; 0 = no cap)'.format(DEFAULT_EDGE_LIMIT))
    parser_uses.add_argument('--offset', type=int, default=0, help='Row offset for paging (default: 0)')

    # code <fqn> [--project <name>]
    parser_code = subparsers.add_parser('code', help='Get source code body of a symbol')
    parser_code.add_argument('fqn', help='Fully qualified symbol name')
    parser_code.add_argument('--project', default=None, help='Project name (optional if only one project is registered)')
    parser_code.add_argument('--file', default=None,
        help='Pin a specific declaration when the FQN exists in several files')
    parser_code.add_argument('--line', type=int, default=None,
        help='Pin a specific declaration by its starting line (use with --file)')

    # callers <fqn> [--project <name>]
    parser_callers = subparsers.add_parser('callers', help='Find callers of a symbol')
    parser_callers.add_argument('fqn', help='Fully qualified symbol name')
    parser_callers.add_argument('--project', default=None, help='Project name (optional if only one project is registered)')
    parser_callers.add_argument('--limit', type=int, default=None,
        help='Max rows to return (default: {}; 0 = no cap)'.format(DEFAULT_EDGE_LIMIT))
    parser_callers.add_argument('--offset', type=int, default=0, help='Row offset for paging (default: 0)')

    # callees <fqn> [--project <name>]
    parser_trace = subparsers.add_parser(
        'trace', help='Transitive callers (--up, default) or callees (--down), or a path (--to)')
    parser_trace.add_argument('fqn', help='Fully qualified symbol name')
    parser_trace.add_argument('--project', default=None, help='Project name (optional if only one project is registered)')
    trace_dir = parser_trace.add_mutually_exclusive_group()
    trace_dir.add_argument('--up', dest='direction', action='store_const', const='up',
                           help='Walk callers up to entry points (default)')
    trace_dir.add_argument('--down', dest='direction', action='store_const', const='down',
                           help='Walk callees')
    parser_trace.add_argument('--depth', type=int, default=3,
                              help=f'Hops to walk (default 3, max {MAX_TRACE_DEPTH})')
    parser_trace.add_argument('--to', default=None, metavar='FQN',
                              help='Print one shortest path to FQN instead of the whole walk')
    parser_trace.add_argument('--limit', type=int, default=None,
                              help='Max symbol rows (default 100)')

    parser_callees = subparsers.add_parser('callees', help='Find callees called by a symbol')
    parser_callees.add_argument('fqn', help='Fully qualified symbol name')
    parser_callees.add_argument('--project', default=None, help='Project name (optional if only one project is registered)')
    parser_callees.add_argument('--limit', type=int, default=None,
        help='Max rows to return (default: {}; 0 = no cap)'.format(DEFAULT_EDGE_LIMIT))
    parser_callees.add_argument('--offset', type=int, default=0, help='Row offset for paging (default: 0)')

    # remove <project_name>
    parser_remove = subparsers.add_parser('remove', help='Unregister a project and delete its index')
    parser_remove.add_argument('project', help='Project name')
    parser_remove.add_argument('--keep-db', action='store_true',
        help='Unregister only; leave the SQLite file on disk')

    # selftest
    parser_selftest = subparsers.add_parser('selftest',
        help='Run the bundled fixture regression suite (no target project needed)')
    parser_selftest.add_argument('--only', metavar='TEXT', default=None,
        help='Run only the checks whose description contains TEXT')
    parser_selftest.add_argument('--list', action='store_true',
        help='List check descriptions without verdicts')
    parser_selftest.add_argument('--corpus', metavar='DIR', default=None,
        help='Instead: index DIR (e.g. tests/corpus) and diff every row against a golden dump')
    parser_selftest.add_argument('--golden', metavar='FILE', default=None,
        help='Golden dump for --corpus (default: golden.tsv next to DIR)')
    parser_selftest.add_argument('--update-golden', action='store_true',
        help='With --corpus: rewrite the golden dump instead of diffing')

    # serve [--project <name>]
    parser_serve = subparsers.add_parser('serve', help='Start stdio MCP server for a project')
    parser_serve.add_argument('--project', default=None, help='Project name (optional if only one project is registered)')

    # ui [--port 8420]
    parser_ui = subparsers.add_parser('ui', help='Start local web dashboard on 127.0.0.1')
    parser_ui.add_argument('--port', type=int, default=8420, help='Port to bind to (default: 8420)')

    args = parser.parse_args()
    try:
        _dispatch(args)
    except CgmError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


def _dispatch(args: argparse.Namespace) -> None:
    if args.command == 'index':
        run_index(args.project, args.path, args.jobs, args.exclude, args.incremental)
    elif args.command == 'list':
        run_list()
    elif args.command == 'status':
        run_status(args.project)
    elif args.command == 'find':
        run_find(args.query, args.project, args.limit, args.offset, args.types)
    elif args.command == 'file':
        run_file(args.path, args.project, args.limit, args.offset)
    elif args.command == 'impl':
        run_impl(args.fqn, args.project, args.limit, args.offset)
    elif args.command == 'uses':
        run_uses(args.fqn, args.project, args.limit, args.offset)
    elif args.command == 'code':
        run_code(args.fqn, args.project, args.file, args.line)
    elif args.command == 'callers':
        run_callers(args.fqn, args.project, args.limit, args.offset)
    elif args.command == 'trace':
        run_trace(args.fqn, args.project, args.direction or 'up', args.depth, args.limit, args.to)
    elif args.command == 'callees':
        run_callees(args.fqn, args.project, args.limit, args.offset)
    elif args.command == 'remove':
        run_remove(args.project, args.keep_db)
    elif args.command == 'selftest':
        if args.corpus:
            run_corpus_check(args.corpus, args.golden, args.update_golden)
        else:
            run_selftest(args.only, args.list)
    elif args.command == 'serve':
        run_serve(args.project)
    elif args.command == 'ui':
        run_ui(args.port)


if __name__ == '__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    main()
