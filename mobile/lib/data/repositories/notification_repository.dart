import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';

class NotificationItem {
  final String id;
  final String title;
  final String message;
  final String? time;
  final String type;
  final Color color;

  const NotificationItem({
    this.id = '',
    required this.title,
    required this.message,
    this.time,
    required this.type,
    required this.color,
  });

  static Color colorForType(String rawType) {
    switch (rawType.trim().toUpperCase()) {
      case 'BUY':
        return Colors.cyanAccent;
      case 'SELL':
      case 'SL':
        return Colors.redAccent;
      case 'TARGET':
        return Colors.greenAccent;
      case 'RISK':
        return Colors.purpleAccent;
      case 'BROKER':
        return Colors.blueAccent;
      default:
        return Colors.amberAccent;
    }
  }

  factory NotificationItem.fromJson(Map<String, dynamic> json) {
    final rawType =
        (json['type'] ?? json['category'] ?? json['severity'] ?? 'SYSTEM')
            .toString()
            .trim()
            .toUpperCase();
    final rawTime =
        (json['timestamp'] ?? json['created_at'] ?? json['time'])
            ?.toString()
            .trim();
    final rawTitle = (json['title'] ?? json['symbol'] ?? rawType)
        .toString()
        .trim();
    final rawMessage = (json['message'] ?? json['detail'] ?? '')
        .toString()
        .trim();

    return NotificationItem(
      id: json['id']?.toString() ?? '',
      title: rawTitle.isNotEmpty ? rawTitle : 'Alert',
      message: rawMessage.isNotEmpty ? rawMessage : 'No details provided.',
      time: (rawTime != null && rawTime.isNotEmpty) ? rawTime : null,
      type: rawType.isNotEmpty ? rawType : 'SYSTEM',
      color: colorForType(rawType),
    );
  }
}

class NotificationRepository {
  final http.Client? client;

  NotificationRepository({this.client});

  Future<List<NotificationItem>> getNotifications({int limit = 50}) async {
    final uri = Uri.parse(
      '${ApiConfig.baseUrl}/alerts',
    ).replace(queryParameters: {'limit': '$limit'});

    final httpClient = client;
    final response = await (httpClient != null
            ? httpClient.get(uri, headers: ApiConfig.defaultHeaders())
            : http.get(uri, headers: ApiConfig.defaultHeaders()))
        .timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body);
      if (decoded is! Map<String, dynamic>) {
        throw const FormatException('Invalid notifications response format.');
      }
      final rawAlerts = decoded['alerts'];
      if (rawAlerts is! List) {
        return const [];
      }
      return rawAlerts
          .whereType<Map>()
          .map((e) => NotificationItem.fromJson(Map<String, dynamic>.from(e)))
          .toList();
    }

    if (response.statusCode == 401 || response.statusCode == 403) {
      throw Exception('Authentication required to load notifications.');
    }

    throw Exception(
      'Notifications unavailable (HTTP ${response.statusCode}).',
    );
  }
}
