import 'dart:convert';
import 'package:http/http.dart' as http;
import 'dart:async';
import 'package:flutter/foundation.dart';
import '../models/scan_response_model.dart';
import '../../core/network/api_config.dart';
import '../../core/network/network_manager.dart';

class ScannerRepository {
  final http.Client? httpClient;
  final Future<bool> Function()? healthChecker;

  ScannerRepository({
    this.httpClient,
    this.healthChecker,
  });

  Future<void> _checkHealth() async {
    debugPrint(
      '[RUN-AUDIT] [ScannerRepository] Initiating NetworkManager health check for: ${NetworkManager.instance.baseUrl}',
    );

    final checker = healthChecker;
    final isHealthy = checker != null
        ? await checker()
        : await NetworkManager.instance.checkServerHealth();

    if (!isHealthy) {
      if (NetworkManager.instance.serverType == 'Render') {
        throw Exception(
          'Starting Cloud Server... Render is waking up. Estimated wait 20–60 seconds. Retrying automatically...',
        );
      }
      throw Exception(
        'Local server not running. Please ensure backend is running or connect to the same Wi-Fi. (${NetworkManager.instance.baseUrl})',
      );
    }
  }

  Uri _buildScanUri(String path, Map<String, String> queryParams) {
    final base = Uri.parse('${NetworkManager.instance.baseUrl}$path');
    if (queryParams.isEmpty) return base;
    final merged = Map<String, String>.from(base.queryParameters)
      ..addAll(queryParams);
    return base.replace(queryParameters: merged);
  }

  Future<ScanResponseModel> _fetchScans({
    required String methodLabel,
    required String path,
    required Map<String, String> queryParams,
    required String failurePrefix,
  }) async {
    debugPrint('[RUN-AUDIT] [ScannerRepository] Initiating $methodLabel');
    await _checkHealth();

    final scanUri = _buildScanUri(path, queryParams);
    debugPrint(
      '[RUN-AUDIT] [ScannerRepository] Calling URL: $scanUri | Method: GET',
    );

    try {
      final headers = NetworkManager.instance.defaultHeaders();
      final client = httpClient;
      final responseFuture = client != null
          ? client.get(scanUri, headers: headers)
          : http.get(scanUri, headers: headers);

      final response = await responseFuture.timeout(
        const Duration(seconds: ApiConfig.timeoutSeconds),
        onTimeout: () {
          throw TimeoutException(
            'The scanner took too long to respond. The server might be processing heavy AI loads.',
          );
        },
      );

      debugPrint(
        '[RUN-AUDIT] [ScannerRepository] HTTP Status Code: ${response.statusCode}',
      );

      if (response.statusCode == 200) {
        final Map<String, dynamic> data = json.decode(response.body);
        final parsed = ScanResponseModel.fromJson(data);
        NetworkManager.instance.updateProviderTelemetry(
          provider: parsed.provider,
          providerHealth: parsed.providerHealth,
          fallbackUsed: parsed.fallbackUsed,
          paytmAuthenticated: parsed.paytmAuthenticated,
          marketStatus: parsed.marketStatus,
        );
        return parsed;
      } else {
        throw Exception(
          '$failurePrefix. Status: ${response.statusCode}',
        );
      }
    } on TimeoutException catch (e) {
      throw Exception(e.message);
    } catch (e) {
      throw Exception('Network error: $e');
    }
  }

  Future<ScanResponseModel> getSwingScans({String? universe}) {
    final queryParams = <String, String>{};
    if (universe != null) {
      queryParams['universe'] = universe;
    }
    return _fetchScans(
      methodLabel: 'getSwingScans()',
      path: '/scanner/swing',
      queryParams: queryParams,
      failurePrefix: 'Failed to load swing scans',
    );
  }

  Future<ScanResponseModel> getIntradayScans({String? index, String? exchange}) {
    final queryParams = <String, String>{};
    if (index != null) {
      queryParams['index'] = index;
    }
    if (exchange != null) {
      queryParams['exchange'] = exchange;
    }
    return _fetchScans(
      methodLabel: 'getIntradayScans()',
      path: '/scanner/intraday',
      queryParams: queryParams,
      failurePrefix: 'Failed to load intraday scans',
    );
  }
}
