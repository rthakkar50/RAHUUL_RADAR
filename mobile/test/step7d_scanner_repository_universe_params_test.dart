import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/data/repositories/scanner_repository.dart';

String _sampleResponseJson({
  int totalUniverse = 200,
  int totalScanned = 200,
  String symbol = 'RELIANCE.NS',
  String signal = 'BUY',
}) {
  return jsonEncode({
    'status': 'COMPLETED',
    'total_universe': totalUniverse,
    'total_scanned': totalScanned,
    'qualified_count': 1,
    'filter_rejected_count': 0,
    'no_data_count': 0,
    'rejected_count': 0,
    'wait_count': 0,
    'error_count': 0,
    'buy_count': 1,
    'sell_count': 0,
    'watch_count': 0,
    'market_quality': 'HIGH',
    'exec_time': 1.2,
    'scan_timestamp': 1700000000.0,
    'cache_timestamp': 1700000000.0,
    'is_stale': false,
    'cache_age_seconds': 5.0,
    'provider': 'Yahoo Finance',
    'provider_health': 'HEALTHY',
    'fallback_used': false,
    'paytm_authenticated': false,
    'market_status': 'CLOSED',
    'qualified_results': [
      {
        'Symbol': symbol,
        'Company': 'Reliance',
        'Sector': 'ENERGY',
        'Price': 2500.0,
        'Signal': signal,
        'Score': 82.0,
        'Raw Score': 82.0,
        'Confidence': 85.0,
        'Trend': 'BULLISH',
        'Volume': '1.5M',
        'Risk Reward': '1:2.5',
        'RS Score': 75.0,
        'Entry': 2500.0,
        'Stop Loss': 2450.0,
        'Target 1': 2600.0,
        'Target 2': 2650.0,
        'Target 3': 2700.0,
        'Trade Grade': 'A',
        'Risk Grade': 'LOW',
        'Timestamp': 'LIVE',
      }
    ],
  });
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('STEP 7D — ScannerRepository Universe Parameter Forwarding', () {
    test('1-2. Swing zero-argument and null universe omit query parameter', () async {
      final captured = <Uri>[];
      final repo = ScannerRepository(
        healthChecker: () async => true,
        httpClient: MockClient((req) async {
          captured.add(req.url);
          return http.Response(_sampleResponseJson(), 200);
        }),
      );

      await repo.getSwingScans();
      await repo.getSwingScans(universe: null);

      expect(captured.length, equals(2));
      for (final uri in captured) {
        expect(uri.path, endsWith('/scanner/swing'));
        expect(uri.hasQuery, isFalse);
        expect(uri.queryParameters, isEmpty);
      }
    });

    test('3-7. Swing forwards NIFTY 200, F&O Stocks, Nifty 50, Nifty Bank, and BSE with proper URL encoding', () async {
      final universes = ['NIFTY 200', 'F&O Stocks', 'Nifty 50', 'Nifty Bank', 'BSE'];
      final captured = <Uri>[];
      final repo = ScannerRepository(
        healthChecker: () async => true,
        httpClient: MockClient((req) async {
          captured.add(req.url);
          return http.Response(_sampleResponseJson(), 200);
        }),
      );

      for (final u in universes) {
        await repo.getSwingScans(universe: u);
      }

      expect(captured.length, equals(universes.length));
      for (var i = 0; i < universes.length; i++) {
        final uri = captured[i];
        expect(uri.path, endsWith('/scanner/swing'));
        expect(uri.queryParameters, equals({'universe': universes[i]}));
        expect(uri.queryParameters.containsKey('index'), isFalse);
      }
      // Verify '&' and space are URL-encoded in raw query string for F&O Stocks
      expect(captured[1].query, contains('F%26O'));
    });

    test('8. Swing forwards explicit empty string without substituting default', () async {
      late Uri captured;
      final repo = ScannerRepository(
        healthChecker: () async => true,
        httpClient: MockClient((req) async {
          captured = req.url;
          return http.Response(_sampleResponseJson(), 200);
        }),
      );

      await repo.getSwingScans(universe: '');
      expect(captured.hasQuery, isTrue);
      expect(captured.queryParameters['universe'], equals(''));
    });

    test('9-10. Intraday zero-argument and null index/exchange omit query parameters', () async {
      final captured = <Uri>[];
      final repo = ScannerRepository(
        healthChecker: () async => true,
        httpClient: MockClient((req) async {
          captured.add(req.url);
          return http.Response(_sampleResponseJson(totalUniverse: 184, totalScanned: 184), 200);
        }),
      );

      await repo.getIntradayScans();
      await repo.getIntradayScans(index: null, exchange: null);

      expect(captured.length, equals(2));
      for (final uri in captured) {
        expect(uri.path, endsWith('/scanner/intraday'));
        expect(uri.hasQuery, isFalse);
        expect(uri.queryParameters, isEmpty);
      }
    });

    test('11-14. Intraday forwards All/NSE, Nifty 50/NSE, Nifty Bank/NSE, and All/BSE', () async {
      final cases = [
        {'index': 'All', 'exchange': 'NSE'},
        {'index': 'Nifty 50', 'exchange': 'NSE'},
        {'index': 'Nifty Bank', 'exchange': 'NSE'},
        {'index': 'All', 'exchange': 'BSE'},
      ];
      final captured = <Uri>[];
      final repo = ScannerRepository(
        healthChecker: () async => true,
        httpClient: MockClient((req) async {
          captured.add(req.url);
          return http.Response(_sampleResponseJson(totalUniverse: 50, totalScanned: 50), 200);
        }),
      );

      for (final c in cases) {
        await repo.getIntradayScans(index: c['index'], exchange: c['exchange']);
      }

      expect(captured.length, equals(cases.length));
      for (var i = 0; i < cases.length; i++) {
        final uri = captured[i];
        expect(uri.path, endsWith('/scanner/intraday'));
        expect(uri.queryParameters, equals(cases[i]));
        expect(uri.queryParameters.containsKey('universe'), isFalse);
      }
    });

    test('15. Intraday forwards explicit empty values without substituting defaults', () async {
      late Uri captured;
      final repo = ScannerRepository(
        healthChecker: () async => true,
        httpClient: MockClient((req) async {
          captured = req.url;
          return http.Response(_sampleResponseJson(), 200);
        }),
      );

      await repo.getIntradayScans(index: '', exchange: '');
      expect(captured.queryParameters, equals({'index': '', 'exchange': ''}));
    });

    test('16-19. Response parsing, headers, and HTTP 4xx error propagation remain intact', () async {
      late Map<String, String> capturedHeaders;
      final repoOk = ScannerRepository(
        healthChecker: () async => true,
        httpClient: MockClient((req) async {
          capturedHeaders = req.headers;
          return http.Response(_sampleResponseJson(totalUniverse: 50, totalScanned: 50, symbol: 'TCS.NS'), 200);
        }),
      );

      final parsed = await repoOk.getSwingScans(universe: 'Nifty 50');
      expect(parsed.totalUniverse, equals(50));
      expect(parsed.totalScanned, equals(50));
      expect(parsed.qualifiedResults.single.symbol, equals('TCS.NS'));
      expect(parsed.qualifiedCount, equals(1));
      expect(parsed.status, equals('COMPLETED'));
      expect(capturedHeaders, equals(NetworkManager.instance.defaultHeaders()));

      final repo400 = ScannerRepository(
        healthChecker: () async => true,
        httpClient: MockClient((_) async => http.Response('{"detail":"Unsupported universe"}', 400)),
      );
      expect(
        () => repo400.getSwingScans(universe: 'NIFTY 500'),
        throwsA(predicate((e) => e.toString().contains('Status: 400'))),
      );
    });
  });
}
