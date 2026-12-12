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
  }) async {
    final cleanId = posId.trim();
    if (cleanId.isEmpty) {
      throw ArgumentError('Position ID is required to close a paper position.');
    }
    if (!exitPrice.isFinite || exitPrice <= 0) {
      throw ArgumentError('A valid positive exit price is required.');
    }
    final uri = Uri.parse(
      '${ApiConfig.baseUrl}/paper-trading/positions/${Uri.encodeComponent(cleanId)}/close',
    );
    final response = await _post(
      uri,
      headers: {
        ...ApiConfig.defaultHeaders(),
        'Content-Type': 'application/json',
      },
      body: json.encode({'exit_price': exitPrice, 'reason': reason}),
    ).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body);
      if (decoded is Map<String, dynamic> && decoded['success'] == true) {
        return decoded;
      }
      throw Exception('Paper position close was not confirmed by server.');
    }
    if (response.statusCode == 404) {
      throw Exception('Paper position not found or already closed.');
    }
    throw Exception(
      'Failed to close paper position. Status: ${response.statusCode}',
    );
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

  Future<PaperPerformanceModel> getPerformance() {
    return _fetchResource(
      '/paper-trading/performance',
      'Paper performance',
      PaperPerformanceModel.fromJson,
    );
  }
}
