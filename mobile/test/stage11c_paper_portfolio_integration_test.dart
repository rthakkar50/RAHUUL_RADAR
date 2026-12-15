import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/theme/app_theme.dart';
import 'package:mobile/data/models/live_holdings_model.dart';
import 'package:mobile/data/models/portfolio_model.dart';
import 'package:mobile/data/repositories/live_holdings_repository.dart';
import 'package:mobile/data/repositories/paper_trading_repository.dart';
import 'package:mobile/data/repositories/portfolio_repository.dart';
import 'package:mobile/presentation/screens/portfolio/portfolio_screen.dart';
import 'package:mobile/presentation/screens/portfolio/position_detail_screen.dart';

class _FakePortfolioRepo extends PortfolioRepository {
  int calls = 0;
  int currentQty = 10;

  @override
  Future<PortfolioResponseModel> getPortfolio() async {
    calls++;
    return PortfolioResponseModel(
      summary: const PortfolioSummaryModel(
        startingCapital: 1000000,
        totalCapital: 1000000,
        availableCash: 950000,
        usedMargin: 50000,
        unrealizedPnl: 500,
        realizedPnl: 0,
        todayPnl: 500,
        totalEquity: 1000500,
        overallReturnPct: 0.05,
      ),
      openPositions: currentQty > 0
          ? [
              PositionModel(
                id: 'PAPER-1',
                symbol: 'INFY.NS',
                direction: 'BUY',
                exchange: 'NSE',
                qty: currentQty,
                entryPrice: 1500.0,
                cmp: 1550.0,
                sl: 1450.0,
                target: 1650.0,
                unrealizedPnl: 500.0,
                usedMargin: 15000.0,
                entryTime: '2026-12-13T10:00:00',
                riskReward: '1:3.0',
                status: 'OPEN',
              ),
            ]
          : const [],
      closedPositions: const [],
      insights: PortfolioInsightsModel.fromJson(const {}),
    );
  }
}

class _FakeLiveHoldingsRepo extends LiveHoldingsRepository {
  @override
  Future<LiveHoldingsResponseModel> fetchLiveHoldings() async {
    return const LiveHoldingsResponseModel(
      holdings: [],
      status: 'OK',
      source: 'LIVE_BROKER',
      brokerConnected: true,
      providerHealth: 'HEALTHY',
    );
  }
}

void main() {
  group('STAGE-11C PaperTradingRepository Contracts', () {
    test('Partial close sends close_qty and never calls /orders/*', () async {
      final client = MockClient((req) async {
        expect(req.url.path, isNot(contains('/orders/execute')));
        expect(req.url.path, isNot(contains('/orders/cancel')));
        expect(req.url.path, endsWith('/paper-trading/positions/P1/close'));
        final body = json.decode(req.body) as Map<String, dynamic>;
        expect(body['exit_price'], equals(1550.0));
        expect(body['close_qty'], equals(5));
        return http.Response(
          jsonEncode({
            'success': true,
            'is_partial': true,
            'closed_qty': 5,
            'remaining_qty': 5,
            'status': 'OPEN',
          }),
          200,
        );
      });

      final repo = PaperTradingRepository(client: client);
      final res = await repo.closePosition(
        'P1',
        exitPrice: 1550.0,
        closeQty: 5,
      );
      expect(res['remaining_qty'], equals(5));
    });

    test('modifyPositionLevels sends POST /modify-levels and rejects HTTP 400/404/500', () async {
      final client = MockClient((req) async {
        expect(req.url.path, isNot(contains('/orders/')));
        expect(
          req.url.path,
          endsWith('/paper-trading/positions/P1/modify-levels'),
        );
        final body = json.decode(req.body) as Map<String, dynamic>;
        if (body['sl'] == 1480.0) {
          return http.Response(
            jsonEncode({'success': true, 'sl': 1480.0, 'target': 1650.0}),
            200,
          );
        }
        return http.Response(
          jsonEncode({'detail': 'Invalid SL direction'}),
          400,
        );
      });

      final repo = PaperTradingRepository(client: client);
      final ok = await repo.modifyPositionLevels('P1', sl: 1480.0);
      expect(ok['sl'], equals(1480.0));

      expect(
        repo.modifyPositionLevels('P1', sl: 9999.0),
        throwsA(predicate((e) => e.toString().contains('Invalid SL direction'))),
      );
    });
  });

  group('STAGE-11C PortfolioScreen -> PositionDetailScreen Integration', () {
    testWidgets('Opens with PAPER badge, executes Exit Half & Modify SL/Target, refreshes portfolio', (tester) async {
      final portfolioRepo = _FakePortfolioRepo();
      final recordedPaths = <String>[];

      final client = MockClient((req) async {
        recordedPaths.add(req.url.path);
        expect(req.url.path, isNot(contains('/orders/')));
        if (req.url.path.endsWith('/close')) {
          final body = json.decode(req.body) as Map<String, dynamic>;
          final closeQty = body['close_qty'] as int?;
          if (closeQty != null) {
            portfolioRepo.currentQty = 10 - closeQty;
            return http.Response(
              jsonEncode({
                'success': true,
                'is_partial': true,
                'closed_qty': closeQty,
                'remaining_qty': portfolioRepo.currentQty,
                'status': 'OPEN',
              }),
              200,
            );
          }
          portfolioRepo.currentQty = 0;
          return http.Response(
            jsonEncode({
              'success': true,
              'is_partial': false,
              'closed_qty': 5,
              'remaining_qty': 0,
              'status': 'CLOSED',
            }),
            200,
          );
        }
        if (req.url.path.endsWith('/modify-levels')) {
          final body = json.decode(req.body) as Map<String, dynamic>;
          return http.Response(
            jsonEncode({
              'success': true,
              'sl': body['sl'] ?? 1450.0,
              'target': body['target'] ?? 1650.0,
              'status': 'OPEN',
            }),
            200,
          );
        }
        return http.Response('unexpected', 404);
      });

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: PortfolioScreen(
            portfolioRepository: portfolioRepo,
            liveHoldingsRepository: _FakeLiveHoldingsRepo(),
            paperTradingRepository: PaperTradingRepository(client: client),
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.tap(find.text('Paper Portfolio'));
      await tester.pumpAndSettle();
      final initialCalls = portfolioRepo.calls;

      await tester.tap(find.text('INFY.NS (BUY)'));
      await tester.pumpAndSettle();

      expect(find.text('PAPER POSITION • Status: OPEN'), findsOneWidget);

      // Exit Half
      await tester.ensureVisible(find.widgetWithText(OutlinedButton, 'Exit Half'));
      await tester.tap(find.widgetWithText(OutlinedButton, 'Exit Half'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Confirm Exit Half'));
      await tester.pumpAndSettle();

      expect(find.text('5 shares'), findsOneWidget);
      expect(portfolioRepo.calls, greaterThan(initialCalls));

      // Modify SL
      await tester.tap(find.widgetWithText(OutlinedButton, 'Modify SL'));
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextField), '1490');
      await tester.tap(find.text('Save'));
      await tester.pumpAndSettle();
      expect(find.text('₹1490.00'), findsOneWidget);

      // Full Exit
      await tester.tap(find.widgetWithText(OutlinedButton, 'Exit'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Confirm Exit'));
      await tester.pumpAndSettle();
      expect(find.text('PAPER POSITION • Status: CLOSED'), findsOneWidget);
      expect(recordedPaths.any((p) => p.contains('/orders/')), isFalse);
    });

    testWidgets('Missing CMP blocks Exit and Exit Half safely', (tester) async {
      final client = MockClient((req) async => http.Response('err', 500));
      final actions = BackendPaperPositionActions(
        repository: PaperTradingRepository(client: client),
      );

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: PositionDetailScreen(
            position: const PositionModel(
              id: 'PAPER-NO-CMP',
              symbol: 'SBIN.NS',
              direction: 'BUY',
              exchange: 'NSE',
              qty: 10,
              entryPrice: 800.0,
              cmp: 0.0,
              sl: 760.0,
              target: 880.0,
              unrealizedPnl: 0.0,
              usedMargin: 8000.0,
              entryTime: '2026-12-13T10:00:00',
              riskReward: '1:2.0',
              status: 'OPEN',
            ),
            source: PositionSource.paper,
            paperActions: actions,
          ),
        ),
      );
      await tester.pumpAndSettle();

      final exitBtn = tester.widget<OutlinedButton>(
        find.widgetWithText(OutlinedButton, 'Exit'),
      );
      final halfBtn = tester.widget<OutlinedButton>(
        find.widgetWithText(OutlinedButton, 'Exit Half'),
      );
      expect(exitBtn.onPressed, isNull);
      expect(halfBtn.onPressed, isNull);
      expect(
        find.text('Current market price (CMP) is unavailable; Exit is disabled.'),
        findsOneWidget,
      );
    });

    testWidgets(
      'Failed backend responses never show false success and SELL validation works',
      (tester) async {
        final client = MockClient((req) async {
          if (req.url.path.endsWith('/modify-levels')) {
            final body = json.decode(req.body) as Map<String, dynamic>;
            if ((body['sl'] as num?)?.toDouble() == 1720.0) {
              return http.Response(
                json.encode({
                  'success': true,
                  'position_id': 'PAPER-SELL-1',
                  'sl': 1720.0,
                  'target': 1600.0,
                  'status': 'OPEN',
                }),
                200,
              );
            }
            return http.Response(
              json.encode({'detail': 'Paper position not found or already closed.'}),
              404,
            );
          }
          if (req.url.path.endsWith('/close')) {
            return http.Response(
              json.encode({'detail': 'Invalid close request.'}),
              400,
            );
          }
          return http.Response('unexpected', 500);
        });

        final actions = BackendPaperPositionActions(
          repository: PaperTradingRepository(client: client),
        );

        await tester.pumpWidget(
          MaterialApp(
            theme: AppTheme.darkTheme,
            home: PositionDetailScreen(
              position: const PositionModel(
                id: 'PAPER-SELL-1',
                symbol: 'HDFCBANK.NS',
                direction: 'SELL',
                exchange: 'NSE',
                qty: 8,
                entryPrice: 1700.0,
                cmp: 1680.0,
                sl: 1740.0,
                target: 1600.0,
                unrealizedPnl: 160.0,
                usedMargin: 13600.0,
                entryTime: '2026-12-13T10:05:00',
                riskReward: '1:2.5',
                status: 'OPEN',
              ),
              source: PositionSource.paper,
              paperActions: actions,
            ),
          ),
        );
        await tester.pumpAndSettle();

        // SELL invalid SL (<= CMP 1680) blocked in dialog
        await tester.ensureVisible(find.widgetWithText(OutlinedButton, 'Modify SL'));
        await tester.tap(find.widgetWithText(OutlinedButton, 'Modify SL'));
        await tester.pumpAndSettle();
        await tester.enterText(find.byType(TextField), '1670');
        await tester.tap(find.text('Save'));
        await tester.pumpAndSettle();
        expect(find.text('SELL Stop Loss must be above CMP.'), findsOneWidget);

        // SELL valid SL (> CMP 1680) succeeds
        await tester.enterText(find.byType(TextField), '1720');
        await tester.tap(find.text('Save'));
        await tester.pumpAndSettle();
        expect(find.text('₹1720.00'), findsOneWidget);

        // Failed backend Exit (HTTP 400) shows error and keeps status OPEN
        await tester.tap(find.widgetWithText(OutlinedButton, 'Exit'));
        await tester.pumpAndSettle();
        await tester.tap(find.text('Confirm Exit'));
        await tester.pumpAndSettle();
        expect(find.text('Invalid close request.'), findsOneWidget);
        expect(find.text('PAPER POSITION • Status: OPEN'), findsOneWidget);
        expect(find.text('Paper position HDFCBANK.NS closed.'), findsNothing);
      },
    );
  });
}
