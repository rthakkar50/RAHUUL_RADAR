import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/data/models/live_holdings_model.dart';
import 'package:mobile/data/models/portfolio_model.dart';
import 'package:mobile/data/repositories/live_holdings_repository.dart';
import 'package:mobile/data/repositories/portfolio_repository.dart';
import 'package:mobile/presentation/screens/portfolio/portfolio_screen.dart';

class _MockLiveHoldingsRepo extends LiveHoldingsRepository {
  Future<LiveHoldingsResponseModel> Function() onFetch;
  int calls = 0;

  _MockLiveHoldingsRepo(this.onFetch);

  @override
  Future<LiveHoldingsResponseModel> fetchLiveHoldings() {
    calls += 1;
    return onFetch();
  }
}

class _MockPaperPortfolioRepo extends PortfolioRepository {
  Future<PortfolioResponseModel> Function() onFetch;
  int calls = 0;

  _MockPaperPortfolioRepo(this.onFetch);

  @override
  Future<PortfolioResponseModel> getPortfolio() {
    calls += 1;
    return onFetch();
  }
}

PortfolioResponseModel _paperSample({String symbol = 'PAPER_TCS'}) {
  return PortfolioResponseModel(
    summary: const PortfolioSummaryModel(
      startingCapital: 1000000.0,
      totalCapital: 1015000.0,
      availableCash: 950000.0,
      usedMargin: 50000.0,
      unrealizedPnl: 1200.0,
      realizedPnl: 300.0,
      todayPnl: 1500.0,
      totalEquity: 1001500.0,
      overallReturnPct: 0.15,
    ),
    openPositions: [
      PositionModel(
        id: 'P1',
        symbol: symbol,
        direction: 'BUY',
        exchange: 'NSE',
        qty: 5,
        entryPrice: 3500.0,
        cmp: 3740.0,
        sl: 3400.0,
        target: 4000.0,
        unrealizedPnl: 1200.0,
        usedMargin: 17500.0,
        entryTime: '2026-12-02 10:00:00',
        riskReward: '1 : 5.00',
        status: 'OPEN',
      ),
    ],
    closedPositions: const [],
    insights: PortfolioInsightsModel.fromJson(const {}),
  );
}

LiveHoldingsResponseModel _verifiedLiveSample({String symbol = 'LIVE_RELIANCE'}) {
  return LiveHoldingsResponseModel(
    holdings: [
      LiveHoldingItemModel(
        symbol: symbol,
        exchange: 'NSE',
        qty: 12,
        avgPrice: 2400.0,
        ltp: 2500.0,
        unrealizedPnl: 1200.0,
        totalPnl: 1200.0,
      ),
    ],
    brokerConnected: true,
    activeBroker: 'paytm',
    status: 'OK',
    source: 'LIVE_BROKER',
    providerHealth: 'HEALTHY',
  );
}

void main() {
  testWidgets('1-4. Verified Live Holdings and Paper Portfolio stay strictly isolated', (
    tester,
  ) async {
    final liveRepo = _MockLiveHoldingsRepo(() async => _verifiedLiveSample());
    final paperRepo = _MockPaperPortfolioRepo(() async => _paperSample());

    await tester.pumpWidget(
      MaterialApp(
        home: PortfolioScreen(
          liveHoldingsRepository: liveRepo,
          portfolioRepository: paperRepo,
        ),
      ),
    );
    await tester.pumpAndSettle();

    // Live tab shows Live data only
    expect(find.text('LIVE BROKER'), findsOneWidget);
    expect(find.text('LIVE_RELIANCE'), findsOneWidget);
    expect(find.text('PAPER_TCS'), findsNothing);
    expect(find.text('PAPER TRADING'), findsNothing);

    // Switch to Paper tab: shows Paper data only
    await tester.tap(find.text('Paper Portfolio'));
    await tester.pumpAndSettle();
    expect(find.text('PAPER TRADING'), findsOneWidget);
    expect(find.text('PAPER_TCS (BUY)'), findsOneWidget);
    expect(find.text('LIVE_RELIANCE'), findsNothing);
    expect(find.text('LIVE BROKER'), findsNothing);
  });

  testWidgets('5. brokerConnected=false fails closed', (tester) async {
    final liveRepo = _MockLiveHoldingsRepo(
      () async => const LiveHoldingsResponseModel(
        holdings: [
          LiveHoldingItemModel(symbol: 'LEAK', qty: 1, avgPrice: 10, ltp: 11),
        ],
        brokerConnected: false,
        status: 'OK',
        source: 'LIVE_BROKER',
        providerHealth: 'HEALTHY',
      ),
    );
    final paperRepo = _MockPaperPortfolioRepo(() async => _paperSample());

    await tester.pumpWidget(
      MaterialApp(
        home: PortfolioScreen(
          liveHoldingsRepository: liveRepo,
          portfolioRepository: paperRepo,
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Live broker disconnected'), findsOneWidget);
    expect(find.text('LEAK'), findsNothing);
    expect(find.text('LIVE BROKER'), findsNothing);
  });

  testWidgets('6 & 7. Invalid status, source, or DEGRADED/missing providerHealth fails closed', (
    tester,
  ) async {
    for (final bad in [
      const LiveHoldingsResponseModel(
        holdings: [LiveHoldingItemModel(symbol: 'BAD1', qty: 1, avgPrice: 10, ltp: 11)],
        brokerConnected: true,
        status: 'BROKER_ERROR',
        source: 'LIVE_BROKER',
        providerHealth: 'HEALTHY',
      ),
      const LiveHoldingsResponseModel(
        holdings: [LiveHoldingItemModel(symbol: 'BAD2', qty: 1, avgPrice: 10, ltp: 11)],
        brokerConnected: true,
        status: 'OK',
        source: 'PAPER_SQLITE',
        providerHealth: 'HEALTHY',
      ),
      const LiveHoldingsResponseModel(
        holdings: [LiveHoldingItemModel(symbol: 'BAD3', qty: 1, avgPrice: 10, ltp: 11)],
        brokerConnected: true,
        status: 'OK',
        source: 'LIVE_BROKER',
        providerHealth: 'DEGRADED',
      ),
      const LiveHoldingsResponseModel(
        holdings: [LiveHoldingItemModel(symbol: 'BAD4', qty: 1, avgPrice: 10, ltp: 11)],
        brokerConnected: true,
        status: 'OK',
        source: 'LIVE_BROKER',
        providerHealth: null,
      ),
    ]) {
      final liveRepo = _MockLiveHoldingsRepo(() async => bad);
      final paperRepo = _MockPaperPortfolioRepo(() async => _paperSample());
      await tester.pumpWidget(
        MaterialApp(
          home: PortfolioScreen(
            liveHoldingsRepository: liveRepo,
            portfolioRepository: paperRepo,
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.text('Live holdings unverified'), findsOneWidget);
      expect(find.text(bad.holdings.first.symbol), findsNothing);
    }
  });

  testWidgets('8. Expired Paytm session displays authentication-required state', (
    tester,
  ) async {
    final liveRepo = _MockLiveHoldingsRepo(
      () async => const LiveHoldingsResponseModel(
        holdings: [],
        brokerConnected: false,
        status: 'BROKER_AUTH_ERROR',
        message: 'Paytm session token expired (HTTP 401).',
      ),
    );
    final paperRepo = _MockPaperPortfolioRepo(() async => _paperSample());

    await tester.pumpWidget(
      MaterialApp(
        home: PortfolioScreen(
          liveHoldingsRepository: liveRepo,
          portfolioRepository: paperRepo,
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Paytm session token expired (HTTP 401)'), findsOneWidget);
    expect(find.text('Retry Live'), findsOneWidget);
  });

  testWidgets('9. Live Holdings failure does not block Paper Portfolio', (
    tester,
  ) async {
    final liveRepo = _MockLiveHoldingsRepo(() async => throw Exception('Live timeout'));
    final paperRepo = _MockPaperPortfolioRepo(() async => _paperSample());

    await tester.pumpWidget(
      MaterialApp(
        home: PortfolioScreen(
          liveHoldingsRepository: liveRepo,
          portfolioRepository: paperRepo,
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Unable to load Live Portfolio'), findsOneWidget);
    await tester.tap(find.text('Paper Portfolio'));
    await tester.pumpAndSettle();
    expect(find.text('PAPER TRADING'), findsOneWidget);
    expect(find.text('PAPER_TCS (BUY)'), findsOneWidget);
  });

  testWidgets('10. Paper Portfolio failure does not block Live Holdings', (
    tester,
  ) async {
    final liveRepo = _MockLiveHoldingsRepo(() async => _verifiedLiveSample());
    final paperRepo = _MockPaperPortfolioRepo(() async => throw Exception('Paper DB error'));

    await tester.pumpWidget(
      MaterialApp(
        home: PortfolioScreen(
          liveHoldingsRepository: liveRepo,
          portfolioRepository: paperRepo,
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('LIVE_RELIANCE'), findsOneWidget);
    await tester.tap(find.text('Paper Portfolio'));
    await tester.pumpAndSettle();
    expect(find.text('Unable to load Paper Portfolio'), findsOneWidget);
    expect(find.text('Retry Paper'), findsOneWidget);
  });

  testWidgets('11-13. Independent loading, empty, retry, and single-flight tap guard', (
    tester,
  ) async {
    final liveCompleter = Completer<LiveHoldingsResponseModel>();
    var liveFirst = true;
    final liveRepo = _MockLiveHoldingsRepo(() {
      if (liveFirst) {
        liveFirst = false;
        return Future.error(Exception('Temporary error'));
      }
      return liveCompleter.future;
    });
    final paperRepo = _MockPaperPortfolioRepo(
      () async => PortfolioResponseModel(
        summary: const PortfolioSummaryModel(
          startingCapital: 1000000,
          totalCapital: 1000000,
          availableCash: 1000000,
          usedMargin: 0,
          unrealizedPnl: 0,
          realizedPnl: 0,
          todayPnl: 0,
          totalEquity: 1000000,
          overallReturnPct: 0,
        ),
        openPositions: const [],
        closedPositions: const [],
        insights: PortfolioInsightsModel.fromJson(const {}),
      ),
    );

    await tester.pumpWidget(
      MaterialApp(
        home: PortfolioScreen(
          liveHoldingsRepository: liveRepo,
          portfolioRepository: paperRepo,
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(liveRepo.calls, 1);
    expect(paperRepo.calls, 1);

    await tester.tap(find.text('Retry Live'));
    await tester.pump();
    // Repeated tap while loading must not trigger a duplicate request
    await tester.tap(find.byIcon(Icons.refresh));
    await tester.pump();
    expect(liveRepo.calls, 2);
    expect(paperRepo.calls, 1);

    liveCompleter.complete(
      const LiveHoldingsResponseModel(
        holdings: [],
        brokerConnected: true,
        activeBroker: 'paytm',
        status: 'OK',
        source: 'LIVE_BROKER',
        providerHealth: 'HEALTHY',
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('No live holdings found in connected broker account.'), findsOneWidget);

    await tester.tap(find.text('Paper Portfolio'));
    await tester.pumpAndSettle();
    expect(find.text('No open paper positions.'), findsOneWidget);
  });

  testWidgets('14 & 15. Actual Live/Paper fields mapped without mock/hardcoded values', (
    tester,
  ) async {
    final liveRepo = _MockLiveHoldingsRepo(() async => _verifiedLiveSample());
    final paperRepo = _MockPaperPortfolioRepo(() async => _paperSample());

    await tester.pumpWidget(
      MaterialApp(
        home: PortfolioScreen(
          liveHoldingsRepository: liveRepo,
          portfolioRepository: paperRepo,
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Qty: 12 • Avg Price: ₹2400.00'), findsOneWidget);
    expect(find.text('LTP: ₹2500.00'), findsOneWidget);
    expect(find.text('Unrealized P&L: ₹1200.00'), findsOneWidget);
    // Hardcoded fake strings from legacy screen must not exist
    expect(find.text('+₹14,250.00'), findsNothing);
    expect(find.text('Rating: A+'), findsNothing);
  });
}
