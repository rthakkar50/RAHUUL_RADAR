import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';
import '../models/fno_model.dart';

class FnoRepository {
  final http.Client? client;

  FnoRepository({this.client});

  static double? _parseFiniteDouble(dynamic raw, {bool nonNegative = false}) {
    if (raw == null || raw is bool) return null;
    double? parsed;
    if (raw is num) {
      parsed = raw.toDouble();
    } else if (raw is String) {
      final cleaned = raw.trim().replaceAll(',', '').replaceAll('+', '');
      if (cleaned.isEmpty) return null;
      parsed = double.tryParse(cleaned);
    }
    if (parsed == null || !parsed.isFinite) return null;
    if (nonNegative && parsed < 0) return null;
    return parsed;
  }

  static String? _parseNonEmptyString(dynamic raw) {
    if (raw == null) return null;
    final s = raw.toString().trim();
    return s.isEmpty ? null : s;
  }

  Future<FnoOverviewModel> getFnoOverview({String symbol = 'NIFTY'}) async {
    final uri = Uri.parse(
      '${ApiConfig.baseUrl}/fno/option-chain',
    ).replace(queryParameters: {'symbol': symbol});
    debugPrint(
      '[RUN-AUDIT] [FnoRepository] Fetching option chain for $symbol from: $uri',
    );

    try {
      final httpClient = client;
      final response = await (httpClient != null
              ? httpClient.get(uri, headers: ApiConfig.defaultHeaders())
              : http.get(uri, headers: ApiConfig.defaultHeaders()))
          .timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

      debugPrint(
        '[RUN-AUDIT] [FnoRepository] Response status: ${response.statusCode}',
      );

      if (response.statusCode == 200) {
        final decoded = json.decode(response.body);
        if (decoded is! Map<String, dynamic>) {
          return FnoOverviewModel(
            symbol: symbol,
            errorMessage: 'Invalid option-chain response format.',
          );
        }

        final bool explicitVerifiedLive =
            decoded['is_verified_live'] == true ||
            decoded['verified_live'] == true;
        final bool explicitSynthetic =
            decoded['is_synthetic'] == true ||
            decoded['synthetic'] == true ||
            !explicitVerifiedLive;
        final bool isStale = decoded['is_stale'] == true;

        final rawStrikes = decoded['strikes'];
        final List<OptionChainStrikeModel> strikes = [];

        if (rawStrikes is List<dynamic>) {
          for (final item in rawStrikes) {
            if (item is! Map<String, dynamic>) continue;
            final strike = _parseFiniteDouble(
              item['strike'],
              nonNegative: true,
            );
            if (strike == null || strike <= 0) continue;

            strikes.add(
              OptionChainStrikeModel(
                strike: strike,
                callPrice: _parseFiniteDouble(
                  item['callLtp'],
                  nonNegative: true,
                ),
                callOi: _parseFiniteDouble(item['callOi'], nonNegative: true),
                callOiChange: _parseFiniteDouble(item['callOiChange']),
                callIv: _parseFiniteDouble(item['callIv'], nonNegative: true),
                callGreeks: OptionGreekModel(
                  delta: _parseFiniteDouble(item['callDelta']),
                  gamma: _parseFiniteDouble(item['callGamma']),
                  theta: _parseFiniteDouble(item['callTheta']),
                  vega: _parseFiniteDouble(item['callVega']),
                  rho: _parseFiniteDouble(item['callRho']),
                ),
                putPrice: _parseFiniteDouble(
                  item['putLtp'],
                  nonNegative: true,
                ),
                putOi: _parseFiniteDouble(item['putOi'], nonNegative: true),
                putOiChange: _parseFiniteDouble(item['putOiChange']),
                putIv: _parseFiniteDouble(item['putIv'], nonNegative: true),
                putGreeks: OptionGreekModel(
                  delta: _parseFiniteDouble(item['putDelta']),
                  gamma: _parseFiniteDouble(item['putGamma']),
                  theta: _parseFiniteDouble(item['putTheta']),
                  vega: _parseFiniteDouble(item['putVega']),
                  rho: _parseFiniteDouble(item['putRho']),
                ),
                buildupType: _parseNonEmptyString(item['buildupType']),
              ),
            );
          }
        }

        return FnoOverviewModel(
          symbol: _parseNonEmptyString(decoded['underlying']) ?? symbol,
          spotPrice: _parseFiniteDouble(
            decoded['spotPrice'],
            nonNegative: true,
          ),
          pcr: _parseFiniteDouble(decoded['pcr'], nonNegative: true),
          maxPain: _parseFiniteDouble(decoded['maxPain'], nonNegative: true),
          ivRank: _parseFiniteDouble(decoded['ivRank'], nonNegative: true),
          ivPercentile: _parseFiniteDouble(
            decoded['ivPercentile'],
            nonNegative: true,
          ),
          expiryDate: _parseNonEmptyString(decoded['expiry']),
          marginRequired: _parseFiniteDouble(
            decoded['marginRequirement'],
            nonNegative: true,
          ),
          optionChain: strikes,
          isVerifiedLive: explicitVerifiedLive && !explicitSynthetic,
          isSynthetic: explicitSynthetic,
          isStale: isStale,
          provider: _parseNonEmptyString(decoded['provider']),
          timestamp: _parseNonEmptyString(
            decoded['timestamp'] ?? decoded['last_updated'],
          ),
          statusMessage: _parseNonEmptyString(decoded['status_message']),
        );
      }

      return FnoOverviewModel(
        symbol: symbol,
        errorMessage: 'Option chain unavailable (HTTP ${response.statusCode}).',
      );
    } catch (e, st) {
      debugPrint('[RUN-AUDIT] [FnoRepository] EXCEPTION: $e\n$st');
      return FnoOverviewModel(
        symbol: symbol,
        errorMessage: 'Option chain request failed.',
      );
    }
  }
}
