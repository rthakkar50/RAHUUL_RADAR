import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/data/models/paper_trading_api_models.dart';
import 'package:mobile/data/repositories/paper_trading_repository.dart';
import 'package:mobile/presentation/screens/paper_trading/paper_trading_screen.dart';

class _FakePaperTradingRepository extends PaperTradingRepository {
  final Future<PaperAccountModel> Function() onGetAccount;
  final Future<PaperPositionsResponseModel> Function() onGetPositions;
  final Future<PaperJournalResponseModel> Function() onGetJournal;
  final Future<PaperPerformanceModel> Function() onGetPerformance;

  int accountCalls = 0;
  int positionsCalls = 0;
  int journalCalls = 0;
  int performanceCalls = 0;

  _FakePaperTradingRepository({
    required this.onGetAccount,
    required this.onGetPositions,
    required this.onGetJournal,
    required this.onGetPerformance,
  });

  @override
  Future<PaperAccountModel> getAccount() {
    accountCalls++;
    return onGetAccount();
  }

  @override
  Future<PaperPositionsResponseModel> getPositions() {
    positionsCalls++;
    return onGetPositions();
  }

  @override
  Future<PaperJournalResponseModel> getJournal() {
    journalCalls++;
    return onGetJournal();
  }

  @override
  Future<PaperPerformanceModel> getPerformance() {
    performanceCalls++;
    return onGetPerformance();
  }
}

Widget _wrapScreen(PaperTradingRepository repo) {
  return MaterialApp(home: PaperTradingScreen(repository: repo));
}

void main() {
  testWidgets(
    '1. Renders real account, open/closed positions, journal, and performance without fake values',
    (tester) async {
      final repo = _FakePaperTradingRepository(
        onGetAccount: () async => const PaperAccountModel(
          startingCapital: 1000000.0,
          virtualCapital: 1002500.0,
          availableCash: 952500.0,
          usedMargin: 50000.0,
          buyingPower: 3810000.0,
          realizedPnl: 2000.0,
          unrealizedPnl: 500.0,
          dailyPnl: 2500.0,
          totalEquity: 1002500.0,
          overallReturnPct: 0.25,
          openPositionsCount: 1,
          closedPositionsCount: 1,
          isPaperTrading: true,
          brokerOrderPlaced: false,
        ),
        onGetPositions: () async => const PaperPositionsResponseModel(
          openPositions: [
            PaperPositionModel(
              id: 'p1',
              symbol: 'INFY',
              direction: 'BUY',
              qty: 10,
              entryPrice: 1500.0,
              cmp: 1550.0,
              sl: 1450.0,
              target: 1650.0,
              unrealizedPnl: 500.0,
              status: 'OPEN',
            ),
          ],
          closedPositions: [
            PaperPositionModel(
              id: 'p2',
              symbol: 'SBIN',
              direction: 'BUY',
              qty: 20,
              entryPrice: 800.0,
              exitPrice: 900.0,
              realizedPnl: 2000.0,
              status: 'CLOSED',
            ),
          ],
          isPaperTrading: true,
        ),
        onGetJournal: () async => const PaperJournalResponseModel(
          journalEntries: [
            PaperJournalEntryModel(
              id: 'j1',
              symbol: 'SBIN',
              signal: 'BUY',
              entryPrice: 800.0,
              exitPrice: 900.0,
              qty: 20,
              pnl: 2000.0,
              tradeDate: '2026-12-09',
              result: 'WIN',
              isPaperTrading: true,
            ),
          ],
          totalCount: 1,
        ),
        onGetPerformance: () async => const PaperPerformanceModel(
          totalTrades: 2,
          closedTrades: 1,
          openTrades: 1,
          winningTrades: 1,
          losingTrades: 0,
          winRate: 100.0,
          profitFactor: 20.0,
          expectancy: 2000.0,
          maximumDrawdown: 0.0,
          averageWinner: 2000.0,
          averageLoser: 0.0,
          sharpeRatio: 1.5,
          sortinoRatio: 1.8,
          isPaperTrading: true,
        ),
      );

      await tester.pumpWidget(_wrapScreen(repo));
      await tester.pumpAndSettle();

      // Portfolio tab assertions
      expect(find.text('PAPER TRADING ONLY (ZERO REAL MONEY)'), findsOneWidget);
      expect(find.text('Paper P&L'), findsOneWidget);
      expect(find.text('Daily P&L'), findsNothing);
      expect(find.text('₹1002500.00'), findsOneWidget);
      expect(find.text('INFY (BUY) • Qty: 10'), findsOneWidget);
      expect(find.text('Closed Positions (1)'), findsOneWidget);
      expect(find.text('SBIN (BUY) • Qty: 20'), findsOneWidget);

      // Ensure hardcoded mock strings are completely gone
      expect(find.text('₹7,23,244'), findsNothing);
      expect(find.text('77.1% Win'), findsNothing);
      expect(find.text('PAYTM (BUY) • Qty: 29'), findsNothing);

      // Journal tab assertions
      await tester.tap(find.text('Journal'));
      await tester.pumpAndSettle();
      expect(find.text('SBIN (BUY)'), findsOneWidget);
      expect(find.textContaining('Scanner Signal Breakout'), findsNothing);

      // Analytics tab assertions
      await tester.tap(find.text('Analytics'));
      await tester.pumpAndSettle();
      expect(find.text('100.00%'), findsOneWidget);
      expect(find.text('20.00'), findsOneWidget);
      expect(find.textContaining('Auto & Financials'), findsNothing);
    },
  );

  testWidgets(
    '2. Explicit zero renders as zero while null fields render as unavailable (—)',
    (tester) async {
      final repo = _FakePaperTradingRepository(
        onGetAccount: () async => const PaperAccountModel(
          totalEquity: 0.0,
          buyingPower: null,
          usedMargin: 0.0,
          dailyPnl: null,
          availableCash: 0.0,
          realizedPnl: null,
          overallReturnPct: 0.0,
        ),
        onGetPositions: () async => const PaperPositionsResponseModel(
          openPositions: [],
          closedPositions: [],
        ),
        onGetJournal: () async =>
            const PaperJournalResponseModel(journalEntries: [], totalCount: 0),
        onGetPerformance: () async => const PaperPerformanceModel(),
      );

      await tester.pumpWidget(_wrapScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('₹0.00'), findsNWidgets(3));
      expect(find.text('—'), findsNWidgets(3));
      expect(find.text('No open positions'), findsOneWidget);
    },
  );

  testWidgets(
    '3. Partial failures isolate errors without erasing successful sections & retry works',
    (tester) async {
      bool failAccount = true;
      final repo = _FakePaperTradingRepository(
        onGetAccount: () async {
          if (failAccount) {
            throw const PaperTradingUnavailableException(
              'Paper account is currently unavailable (503).',
            );
          }
          return const PaperAccountModel(totalEquity: 1000000.0);
        },
        onGetPositions: () async => const PaperPositionsResponseModel(
          openPositions: [
            PaperPositionModel(
              id: 'p1',
              symbol: 'TCS',
              direction: 'BUY',
              qty: 5,
              status: 'OPEN',
            ),
          ],
          closedPositions: [],
        ),
        onGetJournal: () async {
          throw Exception('Journal failed');
        },
        onGetPerformance: () async {
          throw const PaperTradingUnavailableException(
            'Performance unavailable (503).',
          );
        },
      );

      await tester.pumpWidget(_wrapScreen(repo));
      await tester.pumpAndSettle();

      // Account failed (503), yet Positions succeeded and rendered TCS
      expect(
        find.text('Paper account is currently unavailable (503).'),
        findsOneWidget,
      );
      expect(find.text('TCS (BUY) • Qty: 5'), findsOneWidget);

      // Retry account after clearing failure
      failAccount = false;
      await tester.tap(find.text('Retry'));
      await tester.pumpAndSettle();
      expect(repo.accountCalls, 2);
      expect(find.text('₹1000000.00'), findsOneWidget);

      // Journal failure shows retryable error
      await tester.tap(find.text('Journal'));
      await tester.pumpAndSettle();
      expect(find.text('Unable to load paper journal.'), findsOneWidget);

      // Performance 503 shows unavailable banner
      await tester.tap(find.text('Analytics'));
      await tester.pumpAndSettle();
      expect(
        find.text('Paper performance is currently unavailable (503).'),
        findsOneWidget,
      );
    },
  );

  testWidgets(
    '4. Loading state displays indicator and disposing mid-flight causes no errors',
    (tester) async {
      final accountCompleter = Completer<PaperAccountModel>();
      final positionsCompleter = Completer<PaperPositionsResponseModel>();
      final journalCompleter = Completer<PaperJournalResponseModel>();
      final perfCompleter = Completer<PaperPerformanceModel>();

      final repo = _FakePaperTradingRepository(
        onGetAccount: () => accountCompleter.future,
        onGetPositions: () => positionsCompleter.future,
        onGetJournal: () => journalCompleter.future,
        onGetPerformance: () => perfCompleter.future,
      );

      await tester.pumpWidget(_wrapScreen(repo));
      expect(find.byType(CircularProgressIndicator), findsNWidgets(2));

      // Dispose screen before futures resolve
      await tester.pumpWidget(const MaterialApp(home: SizedBox.shrink()));
      accountCompleter.complete(
        const PaperAccountModel(totalEquity: 1000000.0),
      );
      positionsCompleter.complete(
        const PaperPositionsResponseModel(
          openPositions: [],
          closedPositions: [],
        ),
      );
      journalCompleter.complete(
        const PaperJournalResponseModel(journalEntries: []),
      );
      perfCompleter.complete(const PaperPerformanceModel());
      await tester.pumpAndSettle();
    },
  );
}
