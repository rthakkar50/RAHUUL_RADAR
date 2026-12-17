import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';
import '../../presentation/screens/stock_detail/stock_detail_screen.dart';

class StockOhlcvRepository {
  static final StockOhlcvRepository _instance = StockOhlcvRepository._internal();
  factory StockOhlcvRepository() => _instance;
  StockOhlcvRepository._internal();

  Future<List<StockOhlcvCandle>> fetchOhlcv(
    String symbol,
    String timeframe, {
    http.Client? client,
    String? baseUrl,
  }) async {
    final cleanSym = symbol.trim();
    if (cleanSym.isEmpty) {
      throw ArgumentError('Symbol is required to load OHLCV chart.');
    }

    final encodedSym = Uri.encodeComponent(cleanSym);
    final encodedTf = Uri.encodeQueryComponent(timeframe);
    final url = '${baseUrl ?? ApiConfig.baseUrl}/stocks/$encodedSym/ohlcv?timeframe=$encodedTf';
    debugPrint('[RUN-AUDIT] [StockOhlcvRepository] Fetching OHLCV from: $url');

    final uri = Uri.parse(url);
    final headers = ApiConfig.defaultHeaders();
    final response = client != null
        ? await client.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds))
        : await http.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    debugPrint('[RUN-AUDIT] [StockOhlcvRepository] Response status: ${response.statusCode}');

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body) as Map<String, dynamic>;
      final rawCandles = decoded['candles'] as List<dynamic>? ?? const [];
      final candles = <StockOhlcvCandle>[];
      for (final raw in rawCandles) {
        if (raw is! Map<String, dynamic>) continue;
        final ts = DateTime.tryParse((raw['timestamp'] ?? '').toString());
        final o = (raw['open'] as num?)?.toDouble();
        final h = (raw['high'] as num?)?.toDouble();
        final l = (raw['low'] as num?)?.toDouble();
        final c = (raw['close'] as num?)?.toDouble();
        final v = (raw['volume'] as num?)?.toDouble();
        if (ts == null || o == null || h == null || l == null || c == null) continue;
        final candle = StockOhlcvCandle(
          timestamp: ts,
          open: o,
          high: h,
          low: l,
          close: c,
          volume: v,
        );
        if (candle.isValid) {
          candles.add(candle);
        }
      }
      return candles;
    }

    if (response.statusCode == 400) {
      throw Exception('Unsupported timeframe or symbol for OHLCV.');
    }
    if (response.statusCode == 401 || response.statusCode == 403) {
      throw Exception('Authentication required for OHLCV (HTTP ${response.statusCode}).');
    }
    throw Exception('Failed to load OHLCV chart (HTTP ${response.statusCode}).');
  }
}
