import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/data/repositories/paper_trading_repository.dart';
import 'package:mobile/presentation/screens/paper_trading/paper_trading_screen.dart';
import 'package:mobile/presentation/screens/portfolio/portfolio_screen.dart';

void main() {
  group('Stage-14E — PaperTradingScreen Integration & States', () {
    testWidgets('PortfolioScreen -> Paper Trading Engine opens, pops back, and repeats cleanly', (tester) async {
      await tester.pumpWidget(const MaterialApp(home: PortfolioScreen()));
      await tester.pump();

      for (int i = 0; i < 2; i++) {
        final btn = find.byIcon(Icons.note_alt_outlined);
        expect(btn, findsOneWidget);
        await tester.tap(btn);
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 350));

        expect(find.byType(PaperTradingScreen), findsOneWidget);
        expect(find.text('Paper Trading Engine'), findsOneWidget);
        expect(find.text('Journal'), findsOneWidget);
        expect(find.text('Analytics'), findsOneWidget);

        await tester.tap(find.byType(BackButton));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 500));

        expect(find.byType(PortfolioScreen), findsOneWidget);
        expect(find.byType(PaperTradingScreen), findsNothing);
      }
      expect(tester.takeException(), isNull);
    });

    testWidgets('PaperTradingScreen renders mocked /paper-trading/* data and handles 503', (tester) async {
      NetworkManager.instance.setCachedTradingKeyForTesting('TEST_KEY');
      addTearDown(() => NetworkManager.instance.setCachedTradingKeyForTesting(null));

      final okClient = MockClient((req) async {
        if (req.url.path.endsWith('/account')) {
          return http.Response(
            json.encode({
              'status': 'ok',
              'account': {
                'capital': 1000000.0,
                'cash_balance': 950000.0,
                'equity': 1025000.0,
                'realized_pnl': 15000.0,
                'unrealized_pnl': 10000.0,
                'open_positions_count': 1,
                'closed_trades_count': 2,
              },
            }),
            200,
          );
        }
        if (req.url.path.endsWith('/positions')) {
          return http.Response(json.encode({'status': 'ok', 'positions': []}), 200);
        }
        if (req.url.path.endsWith('/journal')) {
          return http.Response(json.encode({'status': 'ok', 'trades': []}), 200);
        }
        return http.Response(
          json.encode({
            'status': 'ok',
            'performance': {
              'total_trades': 2,
              'win_rate_pct': 50.0,
              'profit_factor': 1.5,
              'net_pnl': 15000.0,
            },
          }),
          200,
        );
      });

      final repo = PaperTradingRepository(client: okClient);
      await tester.pumpWidget(MaterialApp(home: PaperTradingScreen(repository: repo)));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
      expect(find.text('Paper Trading Engine'), findsOneWidget);

      // 503 unavailable state
      final unavailClient = MockClient((_) async => http.Response('Unavailable', 503));
      final unavailRepo = PaperTradingRepository(client: unavailClient);
      await tester.pumpWidget(
        MaterialApp(
          key: UniqueKey(),
          home: PaperTradingScreen(repository: unavailRepo),
        ),
      );
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
      expect(find.textContaining('Retry'), findsWidgets);
    });
  });
}
