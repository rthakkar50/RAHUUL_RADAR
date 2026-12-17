import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/data/repositories/paper_trading_repository.dart';
import 'package:mobile/presentation/screens/paper_trading/paper_trading_screen.dart';
import 'package:mobile/presentation/widgets/order_preview_modal.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });
  ScanResultModel makeScanItem() {
    return ScanResultModel(
      symbol: 'INFY.NS',
      company: 'Infosys Ltd.',
      sector: 'IT',
      signal: 'BUY',
      price: 1850.0,
      entry: 1850.0,
      stopLoss: 1790.0,
      target1: 1940.0,
      confidence: 89.0,
      trend: 'BULLISH',
      volume: '2.1x',
      riskReward: '1:1.5',
      tradeGrade: 'A',
      riskGrade: 'LOW',
      timestamp: '2026-12-17T10:00:00Z',
    );
  }

  group('Stage-14L — Central Paper Order Execution Integration', () {
    testWidgets('1, 2, 3, 6, 7, 8, 9. Sends exact request, blocks duplicate taps, refreshes, and never calls /orders/execute', (tester) async {
      final calledPaths = <String>[];
      Map<String, dynamic>? capturedBody;
      final completer = Completer<http.Response>();
      var refreshed = false;

      final client = MockClient((req) async {
        calledPaths.add('${req.method} ${req.url.path}');
        if (req.url.path == '/api/v1/paper-trading/orders/execute') {
          capturedBody = jsonDecode(req.body) as Map<String, dynamic>;
          return completer.future;
        }
        if (req.url.path == '/api/v1/paper-trading/positions') {
          return http.Response(
            jsonEncode({
              'status': 'ok',
              'open_positions': [
                {
                  'id': 'paper-99',
                  'symbol': 'INFY.NS',
                  'direction': 'BUY',
                  'qty': 5,
                  'entry_price': 1850.0,
                  'cmp': 1850.0,
                  'sl': 1790.0,
                  'target': 1940.0,
                  'pnl': 0.0,
                  'status': 'OPEN',
                },
              ],
              'closed_positions': [],
            }),
            200,
          );
        }
        return http.Response(jsonEncode({'status': 'ok'}), 200);
      });

      final repo = PaperTradingRepository(client: client);
      await tester.pumpWidget(
        MaterialApp(
          home: Builder(
            builder: (context) => Scaffold(
              body: ElevatedButton(
                onPressed: () => OrderPreviewModal.show(
                  context,
                  makeScanItem(),
                  paperRepository: repo,
                  onOrderExecuted: () => refreshed = true,
                ),
                child: const Text('Open Paper Trade'),
              ),
            ),
          ),
        ),
      );
      await tester.tap(find.text('Open Paper Trade'));
      await tester.pumpAndSettle();

      // Tap Confirm Virtual Order
      await tester.tap(find.text('Confirm Virtual Order'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 20));

      // Loading state + duplicate tap disabled
      expect(find.text('Submitting...'), findsOneWidget);
      await tester.tap(find.text('Submitting...'));
      await tester.pump();
      expect(
        calledPaths.where((p) => p == 'POST /api/v1/paper-trading/orders/execute').length,
        1,
      );

      // Complete backend call
      completer.complete(
        http.Response(
          jsonEncode({
            'success': true,
            'position_id': 'paper-99',
            'symbol': 'INFY.NS',
            'direction': 'BUY',
            'qty': 5,
            'entry_price': 1850.0,
            'sl': 1790.0,
            'target': 1940.0,
            'is_paper_trading': true,
            'broker_order_placed': false,
          }),
          200,
        ),
      );
      await tester.pumpAndSettle();

      expect(capturedBody?['symbol'], 'INFY.NS');
      expect(capturedBody?['direction'], 'BUY');
      expect(capturedBody?['quantity'], 5);
      expect(capturedBody?['price'], 1850.0);
      expect(capturedBody?['sl'], 1790.0);
      expect(capturedBody?['target'], 1940.0);
      expect(refreshed, isTrue);
      expect(calledPaths, contains('GET /api/v1/paper-trading/positions'));
      expect(calledPaths, isNot(contains('POST /api/v1/orders/execute')));
      expect(find.textContaining('ID: paper-99'), findsOneWidget);

      // Tap View Portfolio -> opens PaperTradingScreen
      await tester.tap(find.text('View Portfolio'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));
      expect(find.byType(PaperTradingScreen), findsOneWidget);
    });

    testWidgets('4, 5. HTTP 400 rejection and network error surface honestly without closing or fake success', (tester) async {
      var failWithNetwork = false;
      final client = MockClient((req) async {
        if (failWithNetwork) {
          throw Exception('Network unreachable');
        }
        return http.Response(
          jsonEncode({'detail': 'Paper Trade rejected by Paper Risk Engine limits.'}),
          400,
        );
      });

      final repo = PaperTradingRepository(client: client);
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: SingleChildScrollView(
              child: OrderPreviewModal(
                item: makeScanItem(),
                paperRepository: repo,
              ),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.tap(find.text('Confirm Virtual Order'));
      await tester.pumpAndSettle();
      expect(find.textContaining('Paper Risk Engine limits'), findsOneWidget);
      expect(find.text('Confirm Virtual Order'), findsOneWidget);

      failWithNetwork = true;
      await tester.tap(find.text('Confirm Virtual Order'));
      await tester.pumpAndSettle();
      expect(find.textContaining('Network unreachable'), findsOneWidget);
    });
  });
}
