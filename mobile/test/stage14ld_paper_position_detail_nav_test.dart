import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/repositories/paper_trading_repository.dart';
import 'package:mobile/presentation/screens/paper_trading/paper_trading_screen.dart';
import 'package:mobile/presentation/screens/portfolio/position_detail_screen.dart';

void main() {
  group('Stage-14L-D — PaperTradingScreen -> PositionDetailScreen Navigation & Actions', () {
    testWidgets('1-10. Opens PositionDetail with PositionSource.paper, performs Modify SL/Target, Partial Exit, Full Exit, refreshes, and never calls live orders', (tester) async {
      final calledPaths = <String>[];
      var qty = 10;
      var sl = 360.0;
      var target = 570.0;
      var status = 'OPEN';

      final client = MockClient((req) async {
        calledPaths.add('${req.method} ${req.url.path}');
        if (req.url.path == '/api/v1/paper-trading/account') {
          return http.Response(
            jsonEncode({
              'status': 'ok',
              'account': {
                'virtual_capital': 1000000.0,
                'available_cash': 995700.0,
                'used_margin': 4300.0,
                'buying_power': 3982800.0,
                'realized_pnl': 0.0,
                'unrealized_pnl': 0.0,
                'total_return_pct': 0.0,
              },
            }),
            200,
          );
        }
        if (req.url.path == '/api/v1/paper-trading/positions') {
          final posObj = {
            'id': 'pos-14ld',
            'symbol': 'BIOCON.NS',
            'direction': 'BUY',
            'qty': qty,
            'entry_price': 430.0,
            'cmp': 440.0,
            'sl': sl,
            'target': target,
            'unrealized_pnl': 100.0,
            'used_margin': 430.0 * qty,
            'status': status,
            'entry_time': '2026-12-17T10:00:00Z',
          };
          return http.Response(
            jsonEncode({
              'status': 'ok',
              'open_positions': status == 'OPEN' ? [posObj] : [],
              'closed_positions': status == 'CLOSED' ? [posObj] : [],
            }),
            200,
          );
        }
        if (req.url.path == '/api/v1/paper-trading/journal') {
          return http.Response(jsonEncode({'status': 'ok', 'entries': []}), 200);
        }
        if (req.url.path == '/api/v1/paper-trading/performance') {
          return http.Response(jsonEncode({'status': 'ok', 'performance': {}}), 200);
        }
        if (req.url.path == '/api/v1/paper-trading/positions/pos-14ld/modify-levels') {
          final body = jsonDecode(req.body) as Map<String, dynamic>;
          if (body['sl'] != null) sl = (body['sl'] as num).toDouble();
          if (body['target'] != null) target = (body['target'] as num).toDouble();
          return http.Response(
            jsonEncode({
              'success': true,
              'position_id': 'pos-14ld',
              'sl': sl,
              'target': target,
            }),
            200,
          );
        }
        if (req.url.path == '/api/v1/paper-trading/positions/pos-14ld/close') {
          final body = jsonDecode(req.body) as Map<String, dynamic>;
          final closeQty = body['close_qty'] as int?;
          if (closeQty != null && closeQty < qty) {
            qty -= closeQty;
          } else {
            status = 'CLOSED';
          }
          return http.Response(
            jsonEncode({
              'success': true,
              'position_id': 'pos-14ld',
              'remaining_qty': status == 'OPEN' ? qty : 0,
              'status': status,
            }),
            200,
          );
        }
        return http.Response(jsonEncode({'status': 'ok'}), 200);
      });

      final repo = PaperTradingRepository(client: client);
      await tester.pumpWidget(MaterialApp(home: PaperTradingScreen(repository: repo)));
      await tester.pumpAndSettle();

      // 1-4. Tap BIOCON.NS row -> PositionDetailScreen with PositionSource.paper
      final rowFinder = find.text('BIOCON.NS (BUY) • Qty: 10');
      await tester.ensureVisible(rowFinder);
      await tester.tap(rowFinder);
      await tester.pumpAndSettle();

      expect(find.byType(PositionDetailScreen), findsOneWidget);
      final detailWidget = tester.widget<PositionDetailScreen>(find.byType(PositionDetailScreen));
      expect(detailWidget.position.id, 'pos-14ld');
      expect(detailWidget.source, PositionSource.paper);
      expect(find.text('BIOCON.NS'), findsOneWidget);

      // 6. Modify SL -> 380
      await tester.ensureVisible(find.text('Modify SL'));
      await tester.tap(find.text('Modify SL'));
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextField), '380');
      await tester.tap(find.text('Save'));
      await tester.pumpAndSettle();
      expect(sl, 380.0);

      // 7. Modify Target -> 600
      await tester.ensureVisible(find.text('Modify Target'));
      await tester.tap(find.text('Modify Target'));
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextField), '600');
      await tester.tap(find.text('Save'));
      await tester.pumpAndSettle();
      expect(target, 600.0);

      // 8. Partial Exit -> 5 (half of 10)
      await tester.ensureVisible(find.text('Exit Half'));
      await tester.tap(find.text('Exit Half'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Confirm Exit Half'));
      await tester.pumpAndSettle();
      expect(qty, 5);

      // 5. Back navigation returns to PaperTradingScreen with refreshed qty=5, SL=380, Tgt=600
      await tester.tap(find.byType(BackButton));
      await tester.pumpAndSettle();
      expect(find.byType(PaperTradingScreen), findsOneWidget);
      expect(find.text('BIOCON.NS (BUY) • Qty: 5'), findsOneWidget);

      // 9. Reopen & Full Exit -> CLOSED
      await tester.tap(find.text('BIOCON.NS (BUY) • Qty: 5'));
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('Exit'));
      await tester.tap(find.text('Exit'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Confirm Exit'));
      await tester.pumpAndSettle();
      expect(status, 'CLOSED');

      await tester.tap(find.byType(BackButton));
      await tester.pumpAndSettle();
      expect(find.text('Closed Positions (1)'), findsOneWidget);

      // 10. Zero live broker endpoints called
      expect(calledPaths.any((p) => p.contains('/orders/execute')), isFalse);
      expect(calledPaths.any((p) => p.contains('/orders/cancel')), isFalse);
    });
  });
}
