import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/data/repositories/scanner_repository.dart';
import 'package:mobile/presentation/screens/scanner/scanner_screen.dart';

ScanResultModel _makeResult({
  required String symbol,
  String signal = 'BUY',
  double score = 75.0,
  double confidence = 70.0,
  String trend = 'BULLISH',
  String volume = '1.5M',
  String sector = 'IT',
  String riskReward = '1:2.0',
  String riskGrade = 'LOW',
}) {
  return ScanResultModel.fromJson({
    'Symbol': symbol,
    'Company': symbol,
    'Sector': sector,
    'Price': 1000.0,
    'Signal': signal,
    'Score': score,
    'Raw Score': score,
    'Confidence': confidence,
    'Trend': trend,
    'Volume': volume,
    'Risk Reward': riskReward,
    'RS Score': 70.0,
    'Entry': 1000.0,
    'Stop Loss': 970.0,
    'Target 1': 1060.0,
    'Target 2': 1090.0,
    'Target 3': 1120.0,
    'Trade Grade': 'A',
    'Risk Grade': riskGrade,
    'Timestamp': 'LIVE',
  });
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('MOBILE-SCANNER-02 — Sort Logic', () {
    test('Sorts by AI Score descending and keeps invalid/NaN values last', () {
      final items = [
        _makeResult(symbol: 'A', score: 65.0),
        _makeResult(symbol: 'B', score: double.nan),
        _makeResult(symbol: 'C', score: 91.5),
        _makeResult(symbol: 'D', score: 80.0),
      ];
      final originalOrder = items.map((e) => e.symbol).toList();

      final sorted = ScannerScreen.sortResults(items, 'AI Score');

      expect(
        sorted.map((e) => e.symbol).toList(),
        equals(['C', 'D', 'A', 'B']),
      );
      expect(items.map((e) => e.symbol).toList(), equals(originalOrder));
    });

    test('Sorts by Confidence descending and preserves tie order', () {
      final items = [
        _makeResult(symbol: 'T1', confidence: 72.0),
        _makeResult(symbol: 'HI', confidence: 88.5),
        _makeResult(symbol: 'T2', confidence: 72.0),
        _makeResult(symbol: 'NAN', confidence: double.infinity),
      ];

      final sorted = ScannerScreen.sortResults(items, 'Confidence');

      expect(
        sorted.map((e) => e.symbol).toList(),
        equals(['HI', 'T1', 'T2', 'NAN']),
      );
    });

    test(
      'Sorts by Volume descending across K/M/Cr/plain formats and puts N/A last',
      () {
        final items = [
          _makeResult(symbol: 'SMALL_K', volume: '500K'),
          _makeResult(symbol: 'MISSING', volume: 'N/A'),
          _makeResult(symbol: 'CRORE', volume: '1.2Cr'),
          _makeResult(symbol: 'MILLION', volume: '2.5M'),
          _makeResult(symbol: 'PLAIN', volume: '900,000'),
        ];

        final sorted = ScannerScreen.sortResults(items, 'Volume');

        expect(
          sorted.map((e) => e.symbol).toList(),
          equals(['CRORE', 'MILLION', 'PLAIN', 'SMALL_K', 'MISSING']),
        );
      },
    );

    test('Sorts by R:R descending and puts N/A last', () {
      final items = [
        _makeResult(symbol: 'LOW_RR', riskReward: '1:1.5'),
        _makeResult(symbol: 'NA_RR', riskReward: 'N/A'),
        _makeResult(symbol: 'HIGH_RR', riskReward: '1:3.8'),
        _makeResult(symbol: 'PREFIX_RR', riskReward: 'A | 1:2.4'),
      ];

      final sorted = ScannerScreen.sortResults(items, 'R:R');

      expect(
        sorted.map((e) => e.symbol).toList(),
        equals(['HIGH_RR', 'PREFIX_RR', 'LOW_RR', 'NA_RR']),
      );
    });

    test(
      'Sorts by Risk ascending (LOW before MODERATE before HIGH, UNKNOWN/N/A last)',
      () {
        final items = [
          _makeResult(symbol: 'HIGH', riskGrade: 'HIGH'),
          _makeResult(symbol: 'UNK', riskGrade: 'UNKNOWN'),
          _makeResult(symbol: 'LOW1', riskGrade: 'LOW'),
          _makeResult(symbol: 'MOD', riskGrade: 'MODERATE'),
          _makeResult(symbol: 'LOW2', riskGrade: 'LOW'),
          _makeResult(symbol: 'NA', riskGrade: 'N/A'),
        ];

        final sorted = ScannerScreen.sortResults(items, 'Risk');

        expect(
          sorted.map((e) => e.symbol).toList(),
          equals(['LOW1', 'LOW2', 'MOD', 'HIGH', 'UNK', 'NA']),
        );
      },
    );

    test(
      'buildTabDatasets sorts Swing and Intraday independently without mutating inputs',
      () {
        final swing = [
          _makeResult(symbol: 'S1', score: 60.0, confidence: 90.0),
          _makeResult(symbol: 'S2', score: 85.0, confidence: 65.0),
        ];
        final intraday = [
          _makeResult(symbol: 'I1', score: 55.0, confidence: 82.0),
          _makeResult(symbol: 'I2', score: 92.0, confidence: 70.0),
        ];

        final byScore = ScannerScreen.buildTabDatasets(
          swingResults: swing,
          intradayResults: intraday,
          sortBy: 'AI Score',
        );
        expect(
          byScore.swingList.map((e) => e.symbol).toList(),
          equals(['S2', 'S1']),
        );
        expect(
          byScore.intradayList.map((e) => e.symbol).toList(),
          equals(['I2', 'I1']),
        );

        final byConfidence = ScannerScreen.buildTabDatasets(
          swingResults: swing,
          intradayResults: intraday,
          sortBy: 'Confidence',
        );
        expect(
          byConfidence.swingList.map((e) => e.symbol).toList(),
          equals(['S1', 'S2']),
        );
        expect(
          byConfidence.intradayList.map((e) => e.symbol).toList(),
          equals(['I1', 'I2']),
        );

        expect(swing.map((e) => e.symbol).toList(), equals(['S1', 'S2']));
        expect(intraday.map((e) => e.symbol).toList(), equals(['I1', 'I2']));
      },
    );
  });

  group('MOBILE-SCANNER-02 — ScannerScreen Widget Controls & Refresh', () {
    String emptyResponseJson() => jsonEncode({
      'status': 'COMPLETED',
      'total_universe': 200,
      'total_scanned': 200,
      'qualified_count': 0,
      'filter_rejected_count': 0,
      'no_data_count': 0,
      'rejected_count': 0,
      'wait_count': 0,
      'error_count': 0,
      'buy_count': 0,
      'sell_count': 0,
      'watch_count': 0,
      'market_quality': 'HIGH',
      'exec_time': 0.5,
      'scan_timestamp': 1700000000.0,
      'cache_timestamp': 1700000000.0,
      'is_stale': false,
      'cache_age_seconds': 5.0,
      'provider': 'Yahoo Finance',
      'provider_health': 'HEALTHY',
      'fallback_used': false,
      'paytm_authenticated': false,
      'market_status': 'CLOSED',
      'qualified_results': [],
    });

    testWidgets(
      'AppBar shows read-only universe pill without Universe DropdownButton, switches on tab change, and RefreshIndicator triggers reload on empty & error',
      (WidgetTester tester) async {
        var swingCalls = 0;
        var intradayCalls = 0;
        var failSwing = false;

        final repo = ScannerRepository(
          healthChecker: () async => true,
          httpClient: MockClient((req) async {
            if (req.url.path.endsWith('/scanner/intraday')) {
              intradayCalls++;
              return http.Response(emptyResponseJson(), 200);
            }
            swingCalls++;
            if (failSwing) {
              return http.Response('{"detail":"error"}', 500);
            }
            return http.Response(emptyResponseJson(), 200);
          }),
        );

        await tester.pumpWidget(
          MaterialApp(home: ScannerScreen(repository: repo)),
        );
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 50));

        // Only the Sort DropdownButton should exist; no Universe DropdownButton.
        expect(find.byType(DropdownButton<String>), findsOneWidget);
        expect(find.text('NIFTY 200'), findsOneWidget);
        expect(find.text('NIFTY 500'), findsNothing);
        expect(find.byType(RefreshIndicator), findsOneWidget);
        expect(swingCalls, equals(1));

        // Pull-to-refresh on empty Swing tab triggers another fetch & completes even on error.
        failSwing = true;
        await tester.fling(
          find.descendant(
            of: find.byType(RefreshIndicator),
            matching: find.byType(SingleChildScrollView),
          ),
          const Offset(0, 300),
          1000,
        );
        await tester.pump();
        await tester.pump(const Duration(seconds: 1));
        await tester.pump(const Duration(seconds: 1));
        expect(swingCalls, equals(2));

        // Switch to Intraday tab -> pill updates to F&O Stocks and RefreshIndicator triggers intraday fetch.
        await tester.tap(find.text('Intraday Scanner'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));

        expect(find.text('F&O Stocks'), findsOneWidget);
        expect(find.byType(RefreshIndicator), findsOneWidget);
        expect(intradayCalls, equals(1));

        await tester.fling(
          find.descendant(
            of: find.byType(RefreshIndicator),
            matching: find.byType(SingleChildScrollView),
          ),
          const Offset(0, 300),
          1000,
        );
        await tester.pump();
        await tester.pump(const Duration(seconds: 1));
        await tester.pump(const Duration(seconds: 1));
        expect(intradayCalls, equals(2));

        // Switch back to Swing tab -> pill updates back to NIFTY 200.
        await tester.tap(find.text('Swing Scanner'));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));

        expect(find.text('NIFTY 200'), findsOneWidget);

        // Dispose ScannerScreen cleanly so periodic timer cancels before test exit.
        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump();
      },
    );
  });
}
