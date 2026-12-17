import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';
import '../models/paper_trading_api_models.dart';

class PaperTradingUnavailableException implements Exception {
  final String message;

  const PaperTradingUnavailableException(this.message);

  @override
  String toString() => message;
}

class PaperTradingRepository {
  final http.Client? client;

  PaperTradingRepository({this.client});

  Future<http.Response> _get(Uri url, {Map<String, String>? headers}) {
    final c = client;
    if (c != null) {
      return c.get(url, headers: headers);
    }
    return http.get(url, headers: headers);
  }

  Future<http.Response> _post(
    Uri url, {
    Map<String, String>? headers,
    Object? body,
  }) {
    final c = client;
    if (c != null) {
      return c.post(url, headers: headers, body: body);
    }
    return http.post(url, headers: headers, body: body);
  }

  Future<Map<String, dynamic>> closePosition(
    String posId, {
    required double exitPrice,
    String reason = 'MANUAL_EXIT',
    int? closeQty,
  }) async {
    final cleanId = posId.trim();
    if (cleanId.isEmpty) {
      throw ArgumentError('Position ID is required to close a paper position.');
    }
    if (!exitPrice.isFinite || exitPrice <= 0) {
      throw ArgumentError('A valid positive exit price is required.');
    }
    if (closeQty != null && closeQty <= 0) {
      throw ArgumentError('closeQty must be a positive integer.');
    }
    final uri = Uri.parse(
      '${ApiConfig.baseUrl}/paper-trading/positions/${Uri.encodeComponent(cleanId)}/close',
    );
    final payload = <String, dynamic>{
      'exit_price': exitPrice,
      'reason': reason,
      'close_qty': ?closeQty,
    };
    final response = await _post(
      uri,
      headers: {
        ...ApiConfig.defaultHeaders(),
        'Content-Type': 'application/json',
      },
      body: json.encode(payload),
    ).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body);
      if (decoded is Map<String, dynamic> && decoded['success'] == true) {
        return decoded;
      }
      throw Exception('Paper position close was not confirmed by server.');
    }
    if (response.statusCode == 400) {
      throw Exception(_extractErrorDetail(response.body, 'Invalid close request.'));
    }
    if (response.statusCode == 404) {
      throw Exception('Paper position not found or already closed.');
    }
    throw Exception(
      'Failed to close paper position. Status: ${response.statusCode}',
    );
  }

  Future<Map<String, dynamic>> modifyPositionLevels(
    String posId, {
    double? sl,
    double? target,
  }) async {
    final cleanId = posId.trim();
    if (cleanId.isEmpty) {
      throw ArgumentError('Position ID is required to modify paper levels.');
    }
    if (sl == null && target == null) {
      throw ArgumentError('At least one of sl or target must be provided.');
    }
    if (sl != null && (!sl.isFinite || sl <= 0)) {
      throw ArgumentError('Stop Loss must be a finite positive price.');
    }
    if (target != null && (!target.isFinite || target <= 0)) {
      throw ArgumentError('Target must be a finite positive price.');
    }
    final uri = Uri.parse(
      '${ApiConfig.baseUrl}/paper-trading/positions/${Uri.encodeComponent(cleanId)}/modify-levels',
    );
    final payload = <String, dynamic>{
      'sl': ?sl,
      'target': ?target,
    };
    final response = await _post(
      uri,
      headers: {
        ...ApiConfig.defaultHeaders(),
        'Content-Type': 'application/json',
      },
      body: json.encode(payload),
    ).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body);
      if (decoded is Map<String, dynamic> && decoded['success'] == true) {
        return decoded;
      }
      throw Exception('Paper level update was not confirmed by server.');
    }
    if (response.statusCode == 400) {
      throw Exception(_extractErrorDetail(response.body, 'Invalid SL/Target values.'));
    }
    if (response.statusCode == 404) {
      throw Exception('Paper position not found or already closed.');
    }
    throw Exception(
      'Failed to modify paper position levels. Status: ${response.statusCode}',
    );
  }

  String _extractErrorDetail(String body, String fallback) {
    try {
      final decoded = json.decode(body);
      if (decoded is Map && decoded['detail'] != null) {
        final detail = decoded['detail'].toString().trim();
        if (detail.isNotEmpty) return detail;
      }
    } catch (_) {}
    return fallback;
  }

  Future<T> _fetchResource<T>(
    String endpoint,
    String resourceName,
    T Function(Map<String, dynamic>) fromJson,
  ) async {
    final targetUrl = '${ApiConfig.baseUrl}$endpoint';
    debugPrint(
      '[PaperTradingRepository] GET $endpoint (timeout=${ApiConfig.timeoutSeconds}s)',
    );

    try {
      final response = await _get(
        Uri.parse(targetUrl),
        headers: ApiConfig.defaultHeaders(),
      ).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

      debugPrint(
        '[PaperTradingRepository] GET $endpoint status=${response.statusCode}',
      );

      if (response.statusCode == 200) {
        final decoded = json.decode(response.body);
        if (decoded is Map<String, dynamic>) {
          return fromJson(decoded);
        }
        if (decoded is Map) {
          return fromJson(Map<String, dynamic>.from(decoded));
        }
        throw const FormatException('Expected JSON object envelope');
      }

      if (response.statusCode == 503) {
        throw PaperTradingUnavailableException(
          '$resourceName is currently unavailable (503).',
        );
      }

      throw Exception(
        'Failed to load $resourceName. Status: ${response.statusCode}',
      );
    } on PaperTradingUnavailableException {
      rethrow;
    } on TimeoutException {
      debugPrint(
        '[PaperTradingRepository] GET $endpoint failed: TimeoutException',
      );
      throw Exception(
        '$resourceName request timed out. Please check server status.',
      );
    } on FormatException {
      debugPrint(
        '[PaperTradingRepository] GET $endpoint failed: FormatException',
      );
      throw Exception('Invalid $resourceName response format.');
    } catch (e) {
      debugPrint(
        '[PaperTradingRepository] GET $endpoint failed: ${e.runtimeType}',
      );
      throw Exception('Failed to load $resourceName (${e.runtimeType}).');
    }
  }

  Future<PaperAccountModel> getAccount() {
    return _fetchResource(
      '/paper-trading/account',
      'Paper account',
      PaperAccountModel.fromJson,
    );
  }

  Future<PaperPositionsResponseModel> getPositions() {
    return _fetchResource(
      '/paper-trading/positions',
      'Paper positions',
      PaperPositionsResponseModel.fromJson,
    );
  }

  Future<PaperJournalResponseModel> getJournal() {
    return _fetchResource(
      '/paper-trading/journal',
      'Paper journal',
      PaperJournalResponseModel.fromJson,
    );
  }

  Future<Map<String, dynamic>> executePaperOrder({
    required String symbol,
    required String direction,
    required int quantity,
    required double price,
    required double sl,
    required double target,
    String product = 'CNC',
    String orderType = 'MARKET',
    String? clientOrderId,
  }) async {
    final cleanSymbol = symbol.trim();
    final cleanDir = direction.trim().toUpperCase();
    if (cleanSymbol.isEmpty) {
      throw ArgumentError('Symbol is required for a paper trade.');
    }
    if (cleanDir != 'BUY' && cleanDir != 'SELL') {
      throw ArgumentError('Direction must be BUY or SELL.');
    }
    if (quantity <= 0) {
      throw ArgumentError('Quantity must be a positive integer.');
    }
    if (!price.isFinite || price <= 0) {
      throw ArgumentError('A valid positive entry price is required.');
    }
    if (!sl.isFinite || sl <= 0 || !target.isFinite || target <= 0) {
      throw ArgumentError('Valid positive Stop Loss and Target are required.');
    }
    if (cleanDir == 'BUY' && (sl >= price || target <= price)) {
      throw ArgumentError('For BUY paper orders, SL must be below entry and Target above entry.');
    }
    if (cleanDir == 'SELL' && (sl <= price || target >= price)) {
      throw ArgumentError('For SELL paper orders, SL must be above entry and Target below entry.');
    }

    final uri = Uri.parse('${ApiConfig.baseUrl}/paper-trading/orders/execute');
    final payload = <String, dynamic>{
      'symbol': cleanSymbol,
      'direction': cleanDir,
      'quantity': quantity,
      'product': product,
      'order_type': orderType,
      'price': price,
      'sl': sl,
      'target': target,
      if (clientOrderId != null && clientOrderId.trim().isNotEmpty)
        'client_order_id': clientOrderId.trim(),
    };
    final response = await _post(
      uri,
      headers: {
        ...ApiConfig.defaultHeaders(),
        'Content-Type': 'application/json',
      },
      body: json.encode(payload),
    ).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body);
      if (decoded is Map<String, dynamic> &&
          decoded['success'] == true &&
          decoded['is_paper_trading'] == true &&
          decoded['broker_order_placed'] == false) {
        return decoded;
      }
      throw Exception('Paper trade execution was not confirmed by server.');
    }
    if (response.statusCode == 400 || response.statusCode == 409) {
      throw Exception(_extractErrorDetail(response.body, 'Paper trade rejected.'));
    }
    if (response.statusCode == 401 || response.statusCode == 403) {
      throw Exception('Authentication required for Paper Trading (HTTP ${response.statusCode}).');
    }
    throw Exception(
      'Failed to execute paper trade. Status: ${response.statusCode}',
    );
  }

  Future<PaperPerformanceModel> getPerformance() {
    return _fetchResource(
      '/paper-trading/performance',
      'Paper performance',
      PaperPerformanceModel.fromJson,
    );
  }
}
