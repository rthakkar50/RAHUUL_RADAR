import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/broker/paytm_broker_adapter.dart';
import 'package:mobile/core/execution/execution_validator.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/core/paper_trading/paper_trading_engine.dart';
import 'package:mobile/data/models/scan_response_model.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/data/repositories/ai_master_decision_engine.dart';
import 'package:mobile/data/repositories/scanner_repository.dart';
import 'package:mobile/presentation/screens/orders/order_entry_screen.dart';
import 'package:mobile/presentation/screens/scanner/scanner_screen.dart';
import 'package:mobile/presentation/widgets/unified_scanner_card.dart';

void main() {
  tearDown(() {
    NetworkManager.instance.updateProviderTelemetry(
      provider: 'UNKNOWN',
      providerHealth: 'UNKNOWN',
      fallbackUsed: false,
      paytmAuthenticated: false,
      marketStatus: 'UNKNOWN',
    );
  });

  group('MOBILE-SCANNER-STAGE-02R Null-Safe Migration', () {
    test(
      'ScanResultModel keeps missing/null numerics and signal as null, rejects bool/non-finite, preserves 0',
      () {
        final missing = ScanResultModel.fromJson({
          'symbol': 'RELIANCE',
          'company': 'Reliance Industries',
          'sector': 'ENERGY',
          'price': null,
          'score': true,
          'raw_score': double.nan,
          'confidence': double.infinity,
          'rs_score': 'not-a-number',
          'entry': null,
          'sl': false,
          'target_1': '',
          'exchange': 'NSE',
          'status': 'INSUFFICIENT_DATA',
          'provider': 'ANGEL',
          'candle_count': 0,
        });

        expect(missing.price, isNull);
        expect(missing.score, isNull);
        expect(missing.rawScore, isNull);
        expect(missing.confidence, isNull);
        expect(missing.rsScore, isNull);
        expect(missing.entry, isNull);
        expect(missing.stopLoss, isNull);
        expect(missing.target1, isNull);
        expect(missing.target2, isNull);
        expect(missing.target3, isNull);
        expect(missing.signal, isNull);
        expect(missing.exchange, equals('NSE'));
        expect(missing.status, equals('INSUFFICIENT_DATA'));
        expect(missing.provider, equals('ANGEL'));
        expect(missing.candleCount, equals(0));

        final explicitZero = ScanResultModel.fromJson({
          'symbol': 'TCS',
          'price': 0,
          'score': 0.0,
          'confidence': 0,
          'entry': 0.0,
          'sl': 0,
          'target_1': 0.0,
          'signal': 'WATCH',
        });

        expect(explicitZero.price, equals(0.0));
        expect(explicitZero.score, equals(0.0));
        expect(explicitZero.confidence, equals(0.0));
        expect(explicitZero.entry, equals(0.0));
        expect(explicitZero.stopLoss, equals(0.0));
        expect(explicitZero.target1, equals(0.0));
        expect(explicitZero.signal, equals('WATCH'));
      },
    );

    test(
      'ScanResultModel.copyWith can explicitly clear nullable fields to null',
      () {
        final base = ScanResultModel.fromJson({
          'symbol': 'INFY',
          'price': 1500.0,
          'score': 85.0,
          'confidence': 80.0,
          'entry': 1500.0,
          'sl': 1450.0,
          'target_1': 1600.0,
          'signal': 'BUY',
        });

        final cleared = base.copyWith(
          price: null,
          score: null,
          signal: null,
          entry: null,
          stopLoss: null,
          target1: null,
        );

        expect(cleared.symbol, equals('INFY'));
        expect(cleared.price, isNull);
        expect(cleared.score, isNull);
        expect(cleared.signal, isNull);
        expect(cleared.entry, isNull);
        expect(cleared.stopLoss, isNull);
        expect(cleared.target1, isNull);
        expect(cleared.confidence, equals(80.0));
      },
    );

    test(
      'ScanResponseModel parses freshness and candle coverage without fabricating missing metadata',
      () {
        final resp = ScanResponseModel.fromJson({
          'total_universe': 200,
          'total_scanned': 200,
          'qualified_results': [],
          'provider': 'ANGEL',
          'provider_health': 'HEALTHY',
          'market_data_freshness': 'STALE',
          'market_data_timestamp': '2026-12-10T09:15:00+05:30',
          'market_data_freshness_detail': 'Historical OHLCV unavailable (403)',
          'candle_coverage_verified': false,
        });

        expect(resp.marketDataFreshness, equals('STALE'));
        expect(resp.marketDataTimestamp, equals('2026-12-10T09:15:00+05:30'));
        expect(
          resp.marketDataFreshnessDetail,
          equals('Historical OHLCV unavailable (403)'),
        );
        expect(resp.candleCoverageVerified, isFalse);

        final emptyMeta = ScanResponseModel.fromJson({'qualified_results': []});
        expect(emptyMeta.marketDataFreshness, isNull);
        expect(emptyMeta.marketDataTimestamp, isNull);
        expect(emptyMeta.marketDataFreshnessDetail, isNull);
        expect(emptyMeta.candleCoverageVerified, isNull);
      },
    );

    test(
      'ScannerScreen.buildTabDatasets excludes NO_DATA, INSUFFICIENT_DATA, and null/unrecognized signals',
      () {
        final items = [
          ScanResultModel.fromJson({
            'symbol': 'RELIANCE',
            'signal': 'BUY',
            'score': 90.0,
          }),
          ScanResultModel.fromJson({
            'symbol': 'TCS',
            'signal': 'SELL',
            'score': 82.0,
          }),
          ScanResultModel.fromJson({
            'symbol': 'INFY',
            'signal': 'WATCH',
            'score': 70.0,
          }),
          ScanResultModel.fromJson({
            'symbol': 'SBIN',
            'signal': 'BUY',
            'status': 'no_data',
            'score': 95.0,
          }),
          ScanResultModel.fromJson({
            'symbol': 'HDFCBANK',
            'signal': 'WATCH',
            'status': 'INSUFFICIENT_DATA',
            'score': 88.0,
          }),
          ScanResultModel.fromJson({
            'symbol': 'ICICIBANK',
            'signal': null,
            'score': 80.0,
          }),
          ScanResultModel.fromJson({
            'symbol': 'WIPRO',
            'signal': 'UNKNOWN_SIG',
            'score': 75.0,
          }),
        ];

        final datasets = ScannerScreen.buildTabDatasets(
          swingResults: items,
          intradayResults: items,
        );

        expect(
          datasets.swingList.map((e) => e.symbol).toList(),
          equals(['RELIANCE', 'TCS', 'INFY']),
        );
        expect(
          datasets.intradayList.map((e) => e.symbol).toList(),
          equals(['RELIANCE', 'TCS', 'INFY']),
        );
      },
    );

    test(
      'Trading/AI consumers fail closed on incomplete ScanResultModel',
      () async {
        final incomplete = ScanResultModel.fromJson({
          'symbol': 'RELIANCE',
          'signal': null,
          'price': null,
          'score': null,
          'confidence': null,
          'entry': null,
          'sl': null,
          'target_1': null,
        });

        final val = ExecutionValidator.instance.validateOrder(
          item: incomplete,
          requestedQty: 1,
        );
        expect(val.isValid, isFalse);

        final paperOk = await PaperTradingEngine.instance
            .executePaperTradeFromScanner(incomplete);
        expect(paperOk, isFalse);

        expect(
          () => PaytmBrokerAdapter.instance.generateOrderPreview(
            item: incomplete,
            quantity: 1,
          ),
          throwsStateError,
        );

        final aiDecision = AiMasterDecisionEngine().evaluateStock(incomplete);
        expect(aiDecision.masterSignal, equals('UNAVAILABLE'));
        expect(aiDecision.passesSelfCheck, isFalse);
      },
    );

    testWidgets(
      'UnifiedScannerCard renders -- for null metrics and ₹0.00 for explicit zero',
      (tester) async {
        final nullItem = ScanResultModel.fromJson({
          'symbol': 'RELIANCE',
          'signal': 'WATCH',
          'price': null,
          'score': null,
          'confidence': null,
          'entry': null,
          'sl': null,
          'target_1': null,
          'target_2': null,
        });

        await tester.pumpWidget(
          MaterialApp(
            home: Scaffold(
              body: UnifiedScannerCard(item: nullItem, rank: 1, onTap: () {}),
            ),
          ),
        );

        expect(find.textContaining('Score: -- (--)'), findsOneWidget);
        expect(
          find.textContaining('Entry: -- • Price: -- • SL: --'),
          findsOneWidget,
        );

        final zeroItem = ScanResultModel.fromJson({
          'symbol': 'TCS',
          'signal': 'WATCH',
          'price': 0.0,
          'score': 0.0,
          'confidence': 0.0,
          'entry': 0.0,
          'sl': 0.0,
          'target_1': 0.0,
          'target_2': 0.0,
        });

        await tester.pumpWidget(
          MaterialApp(
            home: Scaffold(
              body: UnifiedScannerCard(item: zeroItem, rank: 1, onTap: () {}),
            ),
          ),
        );

        expect(find.textContaining('Score: 0.0 (0%)'), findsOneWidget);
        expect(
          find.textContaining('Entry: ₹0.00 • Price: ₹0.00 • SL: ₹0.00'),
          findsOneWidget,
        );
      },
    );

    testWidgets(
      'OrderEntryScreen does not prefill missing scan numerics as 0.00',
      (tester) async {
        final incomplete = ScanResultModel.fromJson({
          'symbol': 'INFY',
          'signal': 'BUY',
          'price': null,
          'sl': null,
          'target_1': null,
        });

        await tester.pumpWidget(
          MaterialApp(home: OrderEntryScreen(scanResult: incomplete)),
        );

        expect(find.text('INFY'), findsOneWidget);
        expect(find.text('0.00'), findsNothing);
      },
    );

    testWidgets(
      'ScannerScreen does not show Paytm Unauthenticated or Yahoo Fallback for ANGEL provider',
      (tester) async {
        final mockClient = MockClient((request) async {
          return http.Response(
            json.encode({
              'total_universe': 200,
              'total_scanned': 200,
              'qualified_count': 1,
              'qualified_results': [
                {
                  'symbol': 'RELIANCE',
                  'signal': 'BUY',
                  'price': 2500.0,
                  'score': 88.0,
                  'confidence': 84.0,
                  'entry': 2500.0,
                  'sl': 2450.0,
                  'target_1': 2600.0,
                },
              ],
              'is_stale': false,
              'is_scanning': false,
              'provider': 'ANGEL',
              'provider_health': 'HEALTHY',
              'fallback_used': false,
              'paytm_authenticated': false,
              'market_status': 'OPEN',
              'market_data_freshness': 'STALE',
              'candle_coverage_verified': false,
              'scan_timestamp': 1765350000.0,
              'server_timestamp': 1765350010.0,
            }),
            200,
          );
        });

        final repo = ScannerRepository(
          httpClient: mockClient,
          healthChecker: () async => true,
        );

        await tester.pumpWidget(
          MaterialApp(home: ScannerScreen(repository: repo)),
        );
        await tester.pumpAndSettle();

        expect(find.textContaining('Paytm Unauth'), findsNothing);
        expect(
          find.textContaining('Paytm Money: Unauthenticated'),
          findsNothing,
        );
        expect(find.textContaining('Yahoo Fallback'), findsNothing);
        expect(find.textContaining('ANGEL'), findsWidgets);
        expect(find.textContaining('Freshness: STALE'), findsOneWidget);
      },
    );
  });
}
