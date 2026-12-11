import 'dart:convert';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';
import '../models/live_holdings_model.dart';

class LiveHoldingsRepository {
  final http.Client? client;

  LiveHoldingsRepository({this.client});

  Future<http.Response> _get(Uri url, {Map<String, String>? headers}) {
    final c = client;
    if (c != null) {
      return c.get(url, headers: headers);
    }
    return http.get(url, headers: headers);
  }

  Future<LiveHoldingsResponseModel> fetchLiveHoldings() async {
    final url = Uri.parse('${ApiConfig.baseUrl}/brokers/holdings');

    final response = await _get(
      url,
      headers: ApiConfig.defaultHeaders(),
    ).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = jsonDecode(response.body);
      if (decoded is! Map<String, dynamic>) {
        throw const FormatException('Invalid live holdings response envelope');
      }
      return LiveHoldingsResponseModel.fromJson(decoded);
    }
    if (response.statusCode == 404) {
      throw Exception('Live holdings endpoint unavailable (HTTP 404).');
    }
    throw Exception(
      'Failed to fetch live holdings (${response.statusCode}): ${response.body}',
    );
  }
}
