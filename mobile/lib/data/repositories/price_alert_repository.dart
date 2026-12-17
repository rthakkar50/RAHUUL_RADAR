import 'dart:convert';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';

class PriceAlertItem {
  final String id;
  final String symbol;
  final String condition;
  final double targetPrice;
  final bool notifyTelegram;
  final String status;

  const PriceAlertItem({
    required this.id,
    required this.symbol,
    required this.condition,
    required this.targetPrice,
    required this.notifyTelegram,
    required this.status,
  });

  factory PriceAlertItem.fromJson(Map<String, dynamic> json) {
    return PriceAlertItem(
      id: (json['id'] ?? '').toString(),
      symbol: (json['symbol'] ?? '').toString(),
      condition: (json['condition'] ?? 'ABOVE').toString(),
      targetPrice: (json['target_price'] as num?)?.toDouble() ?? 0.0,
      notifyTelegram: json['notify_telegram'] == 1 || json['notify_telegram'] == true,
      status: (json['status'] ?? 'ACTIVE').toString(),
    );
  }
}

class PriceAlertRepository {
  static final PriceAlertRepository _instance = PriceAlertRepository._internal();
  factory PriceAlertRepository() => _instance;
  PriceAlertRepository._internal();

  Future<List<PriceAlertItem>> fetchAlerts({
    String? symbol,
    http.Client? client,
    String? baseUrl,
  }) async {
    final query = symbol != null && symbol.trim().isNotEmpty
        ? '?symbol=${Uri.encodeQueryComponent(symbol.trim())}'
        : '';
    final uri = Uri.parse('${baseUrl ?? ApiConfig.baseUrl}/price-alerts$query');
    final headers = ApiConfig.defaultHeaders();
    final response = client != null
        ? await client.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds))
        : await http.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body) as Map<String, dynamic>;
      final raw = decoded['alerts'] as List<dynamic>? ?? const [];
      return raw
          .whereType<Map<String, dynamic>>()
          .map(PriceAlertItem.fromJson)
          .toList();
    }
    throw Exception('Failed to load price alerts (HTTP ${response.statusCode}).');
  }

  Future<PriceAlertItem> createAlert({
    required String symbol,
    required String condition,
    required double targetPrice,
    bool notifyTelegram = true,
    http.Client? client,
    String? baseUrl,
  }) async {
    final uri = Uri.parse('${baseUrl ?? ApiConfig.baseUrl}/price-alerts');
    final headers = {
      ...ApiConfig.defaultHeaders(),
      'Content-Type': 'application/json',
    };
    final body = json.encode({
      'symbol': symbol.trim(),
      'condition': condition.trim().toUpperCase(),
      'target_price': targetPrice,
      'notify_telegram': notifyTelegram,
    });
    final response = client != null
        ? await client.post(uri, headers: headers, body: body).timeout(const Duration(seconds: ApiConfig.timeoutSeconds))
        : await http.post(uri, headers: headers, body: body).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body) as Map<String, dynamic>;
      final item = decoded['alert'] as Map<String, dynamic>? ?? const {};
      return PriceAlertItem.fromJson(item);
    }
    throw Exception('Failed to create price alert (HTTP ${response.statusCode}).');
  }

  Future<bool> deleteAlert(
    String alertId, {
    http.Client? client,
    String? baseUrl,
  }) async {
    final uri = Uri.parse('${baseUrl ?? ApiConfig.baseUrl}/price-alerts/$alertId');
    final headers = ApiConfig.defaultHeaders();
    final response = client != null
        ? await client.delete(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds))
        : await http.delete(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));
    if (response.statusCode == 200) return true;
    throw Exception('Failed to delete price alert (HTTP ${response.statusCode}).');
  }
}
