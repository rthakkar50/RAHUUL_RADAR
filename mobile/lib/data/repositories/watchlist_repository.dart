import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';

class WatchlistRepository {
  static final WatchlistRepository _instance = WatchlistRepository._internal();
  factory WatchlistRepository() => _instance;
  WatchlistRepository._internal();

  static String normalizeSymbol(String raw) {
    return raw
        .trim()
        .toUpperCase()
        .replaceAll(RegExp(r'\.(NS|BO)$'), '');
  }

  Future<List<String>> fetchDefaultWatchlistSymbols({
    http.Client? client,
    String? baseUrl,
  }) async {
    final url = '${baseUrl ?? ApiConfig.baseUrl}/watchlists';
    final uri = Uri.parse(url);
    final headers = ApiConfig.defaultHeaders();
    final response = client != null
        ? await client
            .get(uri, headers: headers)
            .timeout(const Duration(seconds: ApiConfig.timeoutSeconds))
        : await http
            .get(uri, headers: headers)
            .timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body) as Map<String, dynamic>;
      final lists = decoded['watchlists'] as List<dynamic>? ?? const [];
      if (lists.isEmpty) return const [];
      Map<String, dynamic>? target;
      for (final item in lists) {
        if (item is Map<String, dynamic> &&
            (item['id'] == 'default' || item['is_default'] == true)) {
          target = item;
          break;
        }
      }
      target ??= lists.first as Map<String, dynamic>;
      final rawSymbols = target['symbols'] as List<dynamic>? ?? const [];
      return rawSymbols
          .map((s) => normalizeSymbol(s.toString()))
          .where((s) => s.isNotEmpty)
          .toList();
    }
    if (response.statusCode == 401 || response.statusCode == 403) {
      throw Exception('Authentication required for watchlist (HTTP ${response.statusCode}).');
    }
    throw Exception('Failed to load watchlist (HTTP ${response.statusCode}).');
  }

  Future<List<String>> setWatchlistSymbols(
    List<String> symbols, {
    String watchlistId = 'default',
    http.Client? client,
    String? baseUrl,
  }) async {
    final normalized = <String>[];
    final seen = <String>{};
    for (final s in symbols) {
      final n = normalizeSymbol(s);
      if (n.isNotEmpty && seen.add(n)) {
        normalized.add(n);
      }
    }

    final url = '${baseUrl ?? ApiConfig.baseUrl}/watchlists/$watchlistId';
    final uri = Uri.parse(url);
    final headers = {
      ...ApiConfig.defaultHeaders(),
      'Content-Type': 'application/json',
    };
    final body = json.encode({'symbols': normalized});
    final response = client != null
        ? await client
            .put(uri, headers: headers, body: body)
            .timeout(const Duration(seconds: ApiConfig.timeoutSeconds))
        : await http
            .put(uri, headers: headers, body: body)
            .timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body) as Map<String, dynamic>;
      final wl = decoded['watchlist'] as Map<String, dynamic>? ?? const {};
      final rawSymbols = wl['symbols'] as List<dynamic>? ?? normalized;
      return rawSymbols
          .map((s) => normalizeSymbol(s.toString()))
          .where((s) => s.isNotEmpty)
          .toList();
    }
    if (response.statusCode == 401 || response.statusCode == 403) {
      throw Exception('Authentication required for watchlist update (HTTP ${response.statusCode}).');
    }
    throw Exception('Failed to update watchlist (HTTP ${response.statusCode}).');
  }

  Future<bool> isWatchlisted(
    String symbol, {
    http.Client? client,
    String? baseUrl,
  }) async {
    final target = normalizeSymbol(symbol);
    if (target.isEmpty) return false;
    final symbols = await fetchDefaultWatchlistSymbols(
      client: client,
      baseUrl: baseUrl,
    );
    return symbols.contains(target);
  }

  Future<bool> toggleSymbol(
    String symbol, {
    String watchlistId = 'default',
    http.Client? client,
    String? baseUrl,
  }) async {
    final target = normalizeSymbol(symbol);
    if (target.isEmpty) {
      throw ArgumentError('Symbol is required to update watchlist.');
    }
    final current = await fetchDefaultWatchlistSymbols(
      client: client,
      baseUrl: baseUrl,
    );
    final updated = List<String>.from(current);
    final bool nowWatchlisted;
    if (updated.contains(target)) {
      updated.removeWhere((s) => s == target);
      nowWatchlisted = false;
    } else {
      updated.add(target);
      nowWatchlisted = true;
    }
    debugPrint('[RUN-AUDIT] [WatchlistRepository] Toggling $target -> watchlisted=$nowWatchlisted');
    final saved = await setWatchlistSymbols(
      updated,
      watchlistId: watchlistId,
      client: client,
      baseUrl: baseUrl,
    );
    return saved.contains(target);
  }
}
