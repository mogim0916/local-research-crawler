"""Seeded, synthetic change benchmark. Run with --self-check before integration.

Use --split both for dev and hold. Reserve --split last for the independent measurement.
generate() yields dataclasses suitable for dataclasses.asdict. measure(compare) accepts the public
comparison callable. The command line imports the real page type only for a product measurement.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass
from types import SimpleNamespace

SEED = 705
PAGES = ("news", "board", "price", "shop", "product", "job", "timetable", "docs", "forum", "ministry",
         "event", "ranking", "recipe", "status")
NOISE = ("space", "unicode", "quotes", "relative", "clock", "today", "views", "likes", "visitors", "comments",
         "token", "tracking", "image", "recommendations", "ad", "teaser", "moved")
QUERY_KEYS = {
    "dev": (("token", "utm_source"),),
    "hold": (("signature", "utm_campaign"),),
    "final": (("nonce", "utm_medium"),),
    "fresh": (("token", "utm_source"), ("signature", "utm_medium"), ("nonce", "utm_campaign"),
              ("sid", "utm_content"), ("X-Amz-Signature", "ref")),
    "last": (("token", "ref"), ("signature", "ref_src"), ("SID", "from"),
             ("nonce", "utm_source"), ("X-Amz-Signature", "trackingCode")),
}


def vocabulary(titles, items, labels, phrases, extras, **captions):
    return SimpleNamespace(
        titles=dict(zip(PAGES, titles.split("|"), strict=True)), items=items.split("|"),
        **dict(zip(("section", "entry", "detail", "price", "rating", "deadline", "departure", "manual",
                    "phone", "effective", "quantity", "updated", "chart"), labels.split("|"), strict=True)),
        **dict(zip(("yes", "no", "open", "closed", "up", "down", "intro", "note"), phrases.split("|"), strict=True)),
        **dict(zip(("picture", "accent", "banner1", "banner2"), extras.split("|"), strict=True)),
        captions={key: options.split("|") for key, options in captions.items()},
    )


WORDS = {
    "dev": {
        "ko": vocabulary(
            "관측소 소식|주민 알림판|입장 요금표|체험 꾸러미|천체 수첩 후기|야간 안내원 채용|셔틀 운행표|별자리 도구 설명서|관측 질문방|관측 지침 공고|밤하늘 축제|인기 투표 순위|"
            "달빛 음료 만들기|예약망 상태",
            "은하|유성|초승달|물병자리|보름달|북두칠성|혜성|망원경",
            "이용 자료|항목|설명|판매가|평점|마감|출발|설치 안내|문의 전화|시행일|우유|수정|득표 순위",
            "주말에는 옥상을 개방합니다.|주말에는 옥상을 개방하지 않습니다.|접수중|마감됨|정상 운영|일시 중단|관측소에서 공개한 자료입니다.|항목을 누르면 자세한 안내가 열립니다.",
            "전경|별빛마당|새 렌즈를 만나세요|여름 캠프 참가 신청",
            relative="{n}분 전", clock="현재 시각 {n}", today="오늘 날짜 {n}",
            views="조회 {n}", likes="좋아요 {n}", visitors="방문자 {n}", comments="댓글 {n}",
            next="자세히", recommendations="추천 글", ad="광고", teaser="오늘의 추천"),
        "en": vocabulary(
            "Harbour bulletin|Marina notices|Day ticket prices|Sailing kits|Dock lamp reviews|Deck crew vacancy|"
            "Ferry timetable|Tide app docs|Kayaking forum|Water safety notice|Regatta entry|Boat rankings|"
            "Sea salt fudge|Booking system",
            "Reef|Gull|Beacon|Pier|Anchor|Sail|Mast|Driftwood",
            "Harbour resources|Item|Notes|Price|Rating|Deadline|Departure|Setup guide|Telephone|Effective date|"
            "Butter|Edited|Rank",
            "The pier will reopen.|The pier will not reopen.|Open for entries|Entries closed|Operational|Outage|"
            "The harbour office published this guide.|Open an entry for full details.",
            "Pier photo|Café deck|Try a sunset cruise|Explore the new lighthouse",
            relative="{n} hours ago", clock="Local time {n}", today="Today {n}",
            views="Views {n}", likes="Likes {n}", visitors="Visitors {n}", comments="Comments {n}",
            next="Learn more", recommendations="Recommended stories", ad="Advertisement", teaser="Featured today"),
        "ja": vocabulary(
            "山小屋だより|登山掲示板|宿泊料金|山の道具一覧|ランタンの評価|山道ガイド募集|登山バス時刻表|地図の使い方|登山相談室|入山規制の告示|山開き受付|人気コース順位|山菜スープの作り方|山小屋予約状況",
            "峠|稜線|渓谷|高原|滝|草原|雪原|頂上",
            "登山資料|項目|説明|価格|評価|締切|発車|導入手順|電話番号|施行日|塩|更新|人気順位",
            "山道は通行できます。|山道は通行できません。|受付中|受付終了|正常稼働|停止中|山小屋からのお知らせです。|各項目に詳しい説明があります。",
            "登山道の写真|ガイド|秋の登山体験|山の写真展",
            relative="{n}分前", clock="現在時刻 {n}", today="本日 {n}",
            views="閲覧数 {n}", likes="いいね {n}", visitors="訪問者数 {n}", comments="コメント {n}",
            next="詳細へ", recommendations="おすすめ記事", ad="広告", teaser="本日の特集"),
    },
    "hold": {
        "ko": vocabulary(
            "숲 복원 기사|생태원 게시판|연간 이용료|정원용품 목록|분갈이 흙 사용기|수목 관리사 모집|순환차 시간표|식물 도감 길잡이|씨앗 나눔터|산림 보호 고시|봄꽃 전시 신청|"
            "관람객 선정 순위|허브차 끓이기|온실 제어 현황",
            "솔잎|단풍|이끼|버드나무|수련|전나무|갈대|대숲",
            "생태원 기록|분류|기록 내용|이용 금액|별점|접수 기한|운행 시각|사용 안내서|연락처|적용 날짜|찻잎|게시|선호도 순위",
            "산책로에 자전거를 허용한다.|산책로에 자전거를 허용하지 않는다.|예약 가능|예약 종료|가동 중|점검 중|식물원에서 전한 현장 소식입니다.|아래 목록에서 관련 기록을 찾아보세요.",
            "온실 사진|생태공원|모종 교환 행사|겨울 정원 산책",
            relative="{n}시간 전", clock="지금 시각 {n}", today="오늘은 {n}",
            views="조회수 {n}", likes="추천 수 {n}", visitors="방문자 수 {n}", comments="댓글 수 {n}",
            next="기록 보기", recommendations="함께 읽을 만한 글", ad="유료 광고", teaser="이 시간 인기 소식"),
        "en": vocabulary(
            "Studio journal|Pottery board|Kiln hire rates|Clay supplies|Glaze feedback|Workshop tutor wanted|"
            "Studio hours|Kiln controller handbook|Ceramics discussions|Crafts council circular|"
            "Open studio registration|Audience favourites|Porcelain slip recipe|Shop service health",
            "Ochre|Slate|Amber|Pearl|Cobalt|Sand|Pine|Indigo",
            "Studio index|Collection|Description|Unit cost|Stars|Closing date|Start time|Reference sheet|Call us|"
            "Valid from|Water|Published|Standings",
            "Visitors may take photos.|Visitors may not take photos.|Available|Sold out|Online|Offline|"
            "A report from the ceramics workshop.|Select a collection to read the notes.",
            "Ceramic detail|Atelier décor|Book a wheel lesson|Browse handmade cups",
            relative="{n} minutes ago", clock="Current time {n}", today="Today's date {n}",
            views="Page views {n}", likes="Like count {n}",
            visitors="Unique visitors {n}", comments="Comment count {n}",
            next="Read on", recommendations="You may also like", ad="Sponsored content", teaser="Editor's picks"),
        "ja": vocabulary(
            "劇場通信|公演のお知らせ|座席料金|舞台用品売り場|台本レビュー|音響スタッフ採用|上演予定表|配信ソフト解説|演劇交流広場|文化事業の公示|朗読会申込|観客投票ランキング|楽屋のおやつ|配信サービス情報",
            "照明|舞台|客席|花道|幕間|楽屋|小道具|音響",
            "劇場案内|種類|内訳|販売額|満足度|申込期限|開演|設定方法|お問い合わせ先|適用開始日|砂糖|掲載|投票結果",
            "途中入場を認めます。|途中入場を認めません。|申込可|満席|配信中|配信停止|劇場の最新情報をお届けします。|公演ごとの記録を確認してください。",
            "舞台の様子|プログラム|春のコンサート|舞台裏ツアー",
            relative="{n}時間前", clock="ただいまの時刻 {n}", today="今日の日付 {n}",
            views="アクセス数 {n}", likes="高評価数 {n}", visitors="来場者数 {n}", comments="コメント数 {n}",
            next="続きを見る", recommendations="関連記事", ad="スポンサー広告", teaser="注目の公演"),
    },
    "final": {
        "ko": vocabulary(
            "보조 링크 재개장 소식|강습반 공지사항|빙상장 대관 요금|스케이트 장갑 모음|눈송이 장갑 착용 후기|정빙차 운전원 구인|주말 강습 시간표|결승선 카메라 길잡이|"
            "빙상장 분실물 찾기|빙상 시설 안전 기준 고시|가족 계주 참가 신청|반 대항 계주 결과|따뜻한 꿀생강차 만드는 법|훈련 영상 중계 현황",
            "눈송이|고드름|서리꽃|첫눈|겨울달|얼음별|안전 수칙|강습 일지",
            "빙상장 자료실|이름|세부 정보|시간당 요금|구매자 평점|지원 마감일|입장|전광판 연결 방법|안내실 전화|시행 날짜|꿀|새 글|결승 순위",
            "일반 개장 시간에 개인 강습을 허용한다.|일반 개장 시간에 개인 강습을 허용하지 않는다.|신청 가능|신청 마감|방송 중|송출 중단|"
            "안전 요원이 매일 빙판을 점검합니다.|강습반 이름을 누르면 훈련 일지가 열립니다.",
            "빙판 위의 선수들|겨울 빙상 교실|내 발에 맞는 스케이트 찾기|주말 아이스쇼 초대권 받기",
            relative="{n}일 전", clock="입력 {n}", today="오늘 {n}",
            views="Hit {n}", likes="추천 {n}", visitors="전체 방문자 {n}", comments="답글 수 {n}",
            next="더보기", recommendations="많이 본 뉴스", ad="AD", teaser="이벤트"),
        "en": vocabulary(
            "New rules for the weaving hall|Class notices|Weaving school fees|Floor looms for sale|Twill loom review|"
            "Weaving assistant wanted|Class schedule|Pattern editor help|Shuttle exchange|Dye disposal regulations|"
            "Visible mending workshop|Weavers’ poll|Flour sizing for warp yarn|Pattern library status",
            "Twill|Herringbone|Honeycomb|Waffle|Huck|Basketweave|Yarn tests|Weave samples",
            "Weaving archive|Name|Details|Term fee|Customer score|Apply by|Class begins|Drafting tutorial|Swap desk|"
            "In force from|Flour|New post|Poll results",
            "Members may work alone after dark.|Members may not work alone after dark.|Registration open|"
            "Registration closed|Ready to download|Temporarily unavailable|"
            "The guild tests every yarn on a handloom.|Select a weave to see a sample of the cloth.",
            "Shuttle and bobbin|Jacquard appliqué|Try a silk warp|Tour the dye house",
            relative="{n} days ago", clock="UTC {n}", today="Date {n}",
            views="Hits {n}", likes="Votes {n}", visitors="Users {n}", comments="replies {n}",
            next="Read more", recommendations="Related", ad="Sponsored", teaser="Featured"),
        "ja": vocabulary(
            "焙煎所に見学通路が完成|焙煎所の掲示板|持ち込み焙煎料金|季節のブレンド一覧|朝霧を飲んだ感想|袋詰めスタッフ募集|焙煎スケジュール|焙煎記録アプリの使い方|"
            "コーヒー好きの質問箱|食品表示基準の改正|飲み比べ会のご案内|ブレンド売れ筋ランキング|急冷式アイスコーヒーの作り方|定期便の発送状況",
            "朝霧|木漏れ日|夕凪|雨音|星屑|陽だまり|豆選び|抽出ノート",
            "焙煎所の資料室|銘柄|内容|焙煎料|総合評価|応募締切|焙煎開始|温度計の接続手順|編集部直通|施行期日|コーヒー豆|新着|販売量順",
            "お子様は試飲室に入れます。|お子様は試飲室に入れません。|予約受付中|予約締切|通常発送|発送停止中|焙煎士が豆の産地を紹介します。|"
            "銘柄を選ぶと、おいしい淹れ方がわかります。",
            "焙煎直後の豆|ブレンド手帳|手挽きミルを試そう|週末の試飲会に参加する",
            relative="{n}日前", clock="現在 {n}", today="今日 {n}",
            views="PV {n}", likes="スキ {n}", visitors="ユニークユーザー数 {n}", comments="返信 {n}",
            next="もっと見る", recommendations="最新記事", ad="PR", teaser="ピックアップ"),
    },
    "fresh": {
        "ko": vocabulary(
            "강변 자전거길 야간 개방 확대|대여소 공지사항|공공 자전거 대여 요금|자전거 벨 고르기|바람결 벨 사용 후기|자전거 정비사 채용|"
            "자전거 셔틀 시간표|주행 기록 앱 도움말|자전거 분실물 게시판|공공 자전거 관리 지침 개정 고시|가족 자전거 행진 참가 신청|"
            "인기 대여소 순위|한입 오트밀 바 만들기|무인 대여소 운영 현황",
            "바람결|물빛|구름발|여울목|노을빛|꽃바퀴|정비 수첩|주행 일지",
            "자전거길 안내|대여소|보관함 번호|시간당 대여료|사용자 평점|지원 마감|출발 시각|경로 파일 내보내기|분실물 센터|시행 예정일|"
            "오트밀|추가 배정|대여 건수 순위",
            "야간에는 자전거를 빌릴 수 있다.|야간에는 자전거를 빌릴 수 없다.|참가 신청 중|접수 마감|대여 가능|반납만 가능|"
            "정비사가 매일 브레이크와 타이어를 확인합니다.|주행 거리는 대여소에 반납하면 자동으로 저장됩니다.",
            "강변 자전거길 전경|두 바퀴 나들이|내 자전거에 맞는 바구니 찾기|무료 공기 주입기 설치 장소 보기",
            relative="{n}분 전|{n}시간 전|{n}일 전|{n}분전|{n}시간전",
            clock="현재 시각 {n}|현재시간 {n}|서버시간 {n}|{n} 기준|{n} 업데이트",
            today="오늘 {n}|오늘 날짜 {n}|오늘은 {n}입니다|{n} 현재|{n} 기준",
            views="조회 {n}|조회수 {n}|조회: {n}|조회수 {n}회|조회수 : {n}",
            likes="좋아요 {n}|추천 {n}|좋아요 {n}개|추천수 {n}|공감 {n}",
            visitors="방문자 {n}|방문자 수 {n}명|오늘 {n}|전체 방문자 {n}|누적 방문자 {n}명",
            comments="댓글 {n}|댓글({n})|댓글 {n}개|{n}개의 댓글|답글 {n}",
            next="더보기|자세히 보기|자세히보기|더 보기|상세보기",
            recommendations="관련기사|관련 기사|추천기사|추천 상품|함께 보면 좋은 글",
            ad="광고|AD|유료 광고|스폰서|[광고]",
            teaser="많이 본 기사|많이 본 뉴스|이 시각 주요뉴스|오늘의 추천|이벤트"),
        "en": vocabulary(
            "Photo lab extends evening hours|Darkroom notices|Scanner lease rates|Large format scanners|"
            "Panorama scanner review|Print technician wanted|Mobile darkroom schedule|Film catalog help|"
            "Lens swap forum|Photographic waste disposal rules|Night photography walk|Readers’ choice gallery|"
            "Oat cookies for the photo walk|Live print queue",
            "Panorama|Pinhole|Portrait|Silhouette|Reflections|Long exposure|Lab log|Contact sheets",
            "Photo library|Print room|Locker number|Annual lease|Customer rating|Application deadline|"
            "Departs|Export a contact sheet|Swap coordinator|Applies from|Rolled oats|Assigned|Most votes",
            "Members can develop film overnight.|Members cannot develop film overnight.|Sign up now|No places left|"
            "Accepting prints|Queue paused|The lab checks the developer before each session.|"
            "Select a thumbnail to see the full frame.",
            "Prints on the drying rack|Café portraits|Order a set of matte prints|Book an evening in the darkroom",
            relative="{n} minutes ago|{n} hours ago|{n} days ago|{n}m ago|{n}h ago",
            clock="Current time: {n}|Local time: {n}|Server time: {n}|Last updated: {n}|{n} UTC",
            today="Today: {n}|Today {n}|Today's date: {n}|Date: {n}|As of {n}",
            views="{n} views|{n} Views|Views: {n}|Views {n}|Page views: {n}",
            likes="{n} likes|{n} Likes|Likes: {n}|Likes {n}|{n} votes",
            visitors="{n} visitors|Visitors: {n}|Total visitors: {n}|{n} unique visitors|{n} users online",
            comments="{n} comments|{n} Comments|Comments ({n})|{n} replies|View comments ({n})",
            next="Read more|Learn more|More|Details|Find out more",
            recommendations="Related|Related Articles|Related Posts|Recommended|You may also like",
            ad="Advertisement|Sponsored|Sponsored Content|Ad|ADVERTISEMENT",
            teaser="Featured|Most Popular|Trending Now|Most Read|Editor's Picks"),
        "ja": vocabulary(
            "水族館が夜間開館を再開|展示室からのお知らせ|年間パスポート料金|海のぬいぐるみ専門店|ラッコのぬいぐるみの口コミ|"
            "水槽清掃スタッフ募集|水族館行きバス時刻表|水槽カメラの操作ガイド|水族館の忘れ物掲示板|水族館の飼育基準改正のお知らせ|"
            "親子で巡る水族館の裏側|好きな生き物ランキング|お魚クッキーの作り方|水槽ライブカメラ配信状況",
            "ラッコ|クラゲ|ペンギン|アザラシ|マンボウ|ウミガメ|飼育日誌|水槽マップ",
            "水族館の図鑑|展示室|水槽番号|年間料金|購入者の評価|応募期限|出発|カメラの切り替え方|遺失物係|施行年月日|薄力粉|増設|得票順",
            "夜間も再入館できます。|夜間は再入館できません。|参加者募集中|募集終了|配信中です|配信を休止しています|"
            "飼育員が毎朝水温を測っています。|生き物の名前を選ぶと水槽の場所がわかります。",
            "大水槽を泳ぐ魚たち|ペンギンのお散歩|水中トンネルを歩こう|海の生き物の絵はがきを集めよう",
            relative="{n}分前|{n}時間前|{n}日前|{n}秒前|{n}週間前",
            clock="現在時刻：{n}|現在時刻 {n}|{n}現在|{n} 更新|日本時間 {n}",
            today="本日 {n}|今日の日付：{n}|本日は{n}です|{n}現在|{n}時点",
            views="{n} 回視聴|{n}回再生|閲覧数：{n}|{n}回閲覧|{n} PV",
            likes="{n}件のいいね|いいね！{n}件|いいね {n}|高評価 {n}|スキ {n}",
            visitors="訪問者数：{n}人|訪問者 {n}人|本日：{n}人|累計：{n}人|{n}人が閲覧中",
            comments="コメント {n}件|コメント（{n}）|{n} 件のコメント|{n}件のコメント|返信 {n}件",
            next="もっと見る|詳細を見る|詳しくはこちら|続きを読む|もっと読む",
            recommendations="関連記事|おすすめ記事|おすすめコンテンツ|こちらもおすすめ|関連商品",
            ad="広告|PR|スポンサー|スポンサーリンク|プロモーション",
            teaser="人気記事|注目の記事|ピックアップ|特集|新着記事"),
    },
    "last": {
        "ko": vocabulary(
            "도서관, 평일 야간 개방 앞두고 출입 규정 확정|이동 도서관 예약 도서 도착 안내|개인 보관함 이용료|삽화 책갈피 모음|종이배 책갈피 구매 후기|"
            "야간 자료실 보조원 모집|이동 도서관 출차 시간표|내 서재 이용 가이드|책 속에 두고 온 편지를 찾습니다|이동 도서관 정차 기준 고시|"
            "우리 가족 그림책 만들기 신청|이달의 이동 도서관 대출 순위|도서관 카페의 단호박 수프|대출 연장 서비스 현황",
            "종이배|잉크방울|연필깎이|색종이|책날개|지우개|사서의 서가|독서 기록장",
            "이동 도서관 자료실|차량명|수령 번호|월 이용료|후기 평점|서류 접수 마감|차고지 출발|도서 목록 저장하기|안내 데스크|시행 시기|두유|수령 가능|대출 권수 순",
            "야간에도 회원증 없이 입장할 수 있다.|야간에는 회원증 없이 입장할 수 없다.|신청 접수 중|신청이 마감되었습니다|연장 가능|연장 불가|"
            "사서가 매주 새로 들어온 책을 소개합니다.|책 표지를 누르면 나만의 서재에 담을 수 있습니다.",
            "정류장에 도착한 이동 도서관|책과 함께하는 저녁|나만의 책갈피 주문하기|이번 주 사서 추천 도서 만나기",
            relative="{n}분 전|{n}시간 전|{n}일 전|{n}분전|{n}시간전",
            clock="{n}|현재 시각 {n}|서버시간 {n}|{n} 기준|{n} 업데이트",
            today="{n}|오늘 {n}|{n} 기준|- {n} 09:00:00|입력 {n} 09:00 · 수정 {n} 10:30",
            views=r"조회수 {n}|조회 {n} · 추천 24|\[조회: {n}\]|조회수 {n}회|ㆍ추천: **21** ㆍ조회: {n}",
            likes="좋아요 {n}|추천 {n}|추천 **{n}**|좋아요 {n}개|공감 {n}",
            visitors="오늘 {n}|방문자 수 {n}명|전체 방문자 {n}|누적 방문자 {n}명|오늘 35 전체 {n}",
            comments="댓글 {n}|댓글({n})|댓글 {n}개|{n}개의 댓글|답글 {n}",
            next="더보기|자세히보기|자세히 보기|더 보기|상세보기",
            recommendations="관련 기사|관련기사|추천 기사|함께 보면 좋은 글|추천 상품",
            ad=r"광고|AD|스폰서|유료 광고|\[광고\]",
            teaser="많이 본 기사|많이 본 뉴스|주요 뉴스|인기기사|이벤트"),
        "en": vocabulary(
            "Museum updates platform rules for steam season|Engine shed noticeboard|Private train hire rates|"
            "Ride-on locomotives for sale|Copper Finch owner reviews|Weekend guard vacancy|First departures|"
            "Train tracker help|Lost whistle at the turntable|Heritage railway inspection requirements|"
            "Cab ride bookings|Visitors’ favorite locomotives|Dining car lemon biscuits|Live fleet status",
            "Copper Finch|Red Kestrel|Silver Lark|Night Heron|Goldfinch|Grey Swift|Driver’s notebook|Engine register",
            "Railway archive|Locomotive|Work order|Daily charter rate|Owner rating|Applications close|Leaves at|"
            "Export a journey log|Engine shed office|Takes effect|Caster sugar|Issued|Visitor poll",
            "Passengers may cross the tracks at the gate.|Passengers may not cross the tracks at the gate.|"
            "Book a place|Fully booked|In service|Out of service|A driver records the highlights of each run.|"
            "Select an engine to see its service record.",
            "Steam engine at the platform|Station café|Build your own model railway|Join a guided tour of the engine shed",
            relative="{n} hours ago|{n} minutes ago|{n} days ago|{n}h ago|({n} months ago)",
            clock="{n}|{n} UTC|Local time: {n}|Last updated: {n}|{n} GMT",
            today="{n}|Today: {n}|As of {n}|Date: {n}|Last updated {n}",
            views="{n} views|{n} Views|Views: {n}|Page views: {n}|4 Downloads  {n} Views",
            likes="{n} likes|{n} Likes|Likes: {n}|{n} votes|{n} Votes",
            visitors="{n} visitors|Visitors: {n}|{n} users online|Total visitors: {n}|{n} unique visitors",
            comments="{n} comments|{n} Comments|Comments ({n})|{n} replies|{n} comments:",
            next="Read more|Learn more|Find out more|Read More|Learn More",
            recommendations="Related Articles|Related Posts|Related Content|Recommended for you|You may also like",
            ad="Advertisement|ADVERTISEMENT|Sponsored|Ad|Sponsored Content",
            teaser="Featured|Most Popular|Most Read|Trending|Editor's Picks"),
        "ja": vocabulary(
            "パン工房が食パンの受け渡し方法を変更|パンの受け取り番号のお知らせ|パンの定期便の料金|焼きたてパンのギフトセット|"
            "小麦日和のレビュー|パン製造補助の求人|パンの焼き上がり予定表|仕込み管理アプリの使い方|パン教室の忘れ物を探しています|"
            "パンのアレルギー表示に関する告示|親子パン教室の申し込み|パンギフトの人気ランキング|パンの耳で作るラスク|パンの発送準備状況",
            "小麦日和|朝の食卓|麦の穂|森のくるみ|おやつの時間|ふんわり食パン|工房日記|パンの目録",
            "パン工房の資料室|セット名|整理券番号|月額料金|レビュー評価|応募締切日|焼き上がり|材料表を印刷する|教室受付|施行予定日|無塩バター|お渡し可|注文数順",
            "ご予約なしで受け取れます。|ご予約なしでは受け取れません。|申し込み受付中|受付を終了しました|発送準備中|発送済み|"
            "職人が毎朝、生地の発酵具合を確かめます。|パンの名前を選ぶと原材料が表示されます。",
            "窯から出したばかりの食パン|ベーカリー通信|焼きたてパンをお取り寄せ|週末のパン教室を体験しよう",
            relative="{n}分前|{n}時間前|{n}日前|{n}秒前|{n}週間前",
            clock="{n}|{n}現在|現在時刻：{n}|{n} 更新|日本時間 {n}",
            today="{n}|本日 {n}|{n}現在|{n}時点|今日の日付：{n}",
            views="{n} 回視聴|{n}回再生|閲覧数：{n}回|{n} PV|アクセス数 {n}",
            likes="いいね {n}|いいね！{n}件|{n}件のいいね|高評価 {n}|スキ {n}",
            visitors="本日：{n}人|訪問者数：{n}人|累計：{n}人|{n}人が閲覧中|今日の訪問者 {n}人",
            comments="コメント {n}件|コメント（{n}）|{n}件のコメント|コメント({n})|返信 {n}件",
            next="もっと見る|続きを読む|詳しくはこちら|詳細を見る|もっと読む",
            recommendations="関連記事|おすすめ記事|こちらもおすすめ|関連商品|あわせて読みたい",
            ad="広告|PR|スポンサーリンク|スポンサー|【PR】",
            teaser="新着記事|人気記事|ピックアップ|特集|注目の記事"),
    },
}


# Each page has its own editorial lead, including short pages without an archive.
LEADS = {
    ("dev", "ko"): (
        "돔 보수가 끝나 방문객에게 관측 공간을 다시 내놓습니다.|게시판에서는 새로 올라온 행사 안내를 확인할 수 있습니다.|"
        "일반 관람권 한 장의 금액입니다. 해설은 요금에 포함됩니다.|야간 답사에 쓸 꾸러미를 골라 보세요.|"
        "작은 가방에도 들어가고 어두운 곳에서 글씨가 잘 보여요.|망원경을 관리하고 단체 관측을 안내할 분을 찾습니다.|"
        "입구에서 관측동까지 가는 평일 차량입니다.|관측 시각을 입력하면 하늘의 지도가 열립니다.|"
        "렌즈를 빌릴 수 있을까요? 대여 문의는 아래에서 받습니다.|야간 조명 기준을 다음과 같이 시행합니다.|"
        "가족과 함께 별을 찾아보세요. 회차마다 따로 신청합니다.|이번 달 방문객이 고른 관측 대상입니다.|"
        "재료를 섞어 약한 불에서 저은 뒤 잔에 나눠 담습니다.|온라인 예매와 현장 발권의 작동 현황입니다."),
    ("dev", "en"): (
        "Repairs to the landing are complete. Crews are taking down the fences.|"
        "Check these notices before casting off.|"
        "One ticket covers the crossing and the return trip.|Choose a kit for your first afternoon on the water.|"
        "The lamp lasted all night even in the rain.|We need a crew member to assist passengers at the dock.|"
        "Weekday boats depart from the floating pier.|Use tide mode to plan a crossing in shallow water.|"
        "Where can I rent a paddle? Contact the harbour office below.|"
        "The new life jacket rules take effect this season.|"
        "Register your team for the evening race.|Boats are listed by the number of votes from spectators.|"
        "Melt the butter before stirring in the sugar. Leave to cool.|Check the availability of online bookings."),
    ("dev", "ja"): (
        "谷を渡る橋の点検が終了しました。|登山前に最新のお知らせをご確認ください。|一泊分の料金です。朝食が付きます。|"
        "日帰りの山歩きに必要な道具を選べます。|夜でも十分に明るくて便利でした。|初心者の案内と安全確認を担当します。|"
        "平日は登山口から山小屋まで運行します。|現在地から山頂までの道を表示できます。|雨具は借りられますか。受付はこちらです。|"
        "保護区域の通行規則を改めます。|春の散策会にご参加ください。|登山者が選んだ景色の良い道です。|"
        "山菜を煮て最後に味を調えます。|空室照会の稼働状況をご確認ください。"),
    ("hold", "ko"): (
        "복원 공사를 마친 뒤 산책로 이용 기준을 정했다.|교육 과정별 준비물은 신청 전에 확인하세요.|"
        "회원 한 명이 한 해 동안 온실을 이용하는 비용입니다.|계절에 맞는 화분과 도구를 한곳에 모았습니다.|"
        "물을 주면 잘 빠지고 흙냄새가 은은합니다.|묘목을 심고 가지치기를 맡을 관리사를 구합니다.|"
        "정문에서 연못까지 운행하는 주말 시간입니다.|잎 모양을 선택해 나무 이름을 찾는 방법입니다.|"
        "빈 화분을 나눠 드립니다. 아래 번호로 연락해 주세요.|어린 나무를 보호하기 위해 채취 금지 구역을 조정합니다.|"
        "해설사와 봄꽃 길을 걷는 행사입니다.|한 해 동안 가장 많은 표를 받은 나무입니다.|"
        "따뜻한 물을 붓고 잎이 펴질 때까지 우려냅니다.|온실별 습도 조절 장치의 가동 여부를 표시합니다."),
    ("hold", "en"): (
        "The studio has adopted a new policy for open days.|Read the cleanup rota before using the benches.|"
        "A single firing includes the use of kiln shelves.|Order pigments for your next batch of test tiles.|"
        "The finish has a soft sheen and feels smooth to the touch.|Teach small groups to throw bowls on the wheel.|"
        "Evening sessions take place in the shared workshop.|Follow the instructions to program the cooling cycle.|"
        "Does anyone have spare trimming tools? Leave a message with the desk.|"
        "The council has revised the grant terms.|"
        "Reserve a place for the glazing demonstration.|The audience voted for these finishes at the winter show.|"
        "Add water slowly while mixing the dry ingredients.|Live availability of the online shop and payment systems."),
    ("hold", "ja"): (
        "新しい観覧ルールが決まりました。|休演日と振替公演をお知らせします。|指定席一枚あたりの金額です。|"
        "舞台で使う道具を取りそろえました。|役ごとに色が違うので読みやすいです。|公演中の音量調整を担当する方を探しています。|"
        "週末の公演は小ホールで行います。|映像に字幕を重ねる手順です。|衣装の交換を希望します。窓口までご連絡ください。|"
        "若手向けの助成制度を変更します。|親子向けの朗読会を開催します。|今季のお気に入りを投票で選びました。|"
        "生地を薄くのばして焼きます。|ライブ映像の配信状況をご案内します。"),
    ("final", "ko"): (
        "한 달간 얼음판을 새로 깐 보조 링크가 문을 열었다. 개인 강습 규정도 바뀌었다.|"
        "강습반별로 준비물과 모이는 곳을 안내합니다.|한 시간 대관료입니다. 정빙 시간은 따로 잡아 드립니다.|"
        "빙상장 매점에서 파는 장갑입니다. 무늬를 고른 뒤 손바닥 너비를 재 주세요.|"
        "손목까지 감싸 줘서 넘어져도 소매 안으로 얼음이 안 들어와요.|"
        "새벽 훈련 전에 빙면을 고르고 얼음 두께를 잴 분을 모십니다.|반마다 몸을 푼 뒤 얼음판에 오르는 시각입니다.|"
        "결승선을 지나는 순간의 기록을 전광판에 띄워 봅시다.|"
        "스케이트 끈을 묶던 벤치에 손목 보호대를 두고 왔어요. 보신 분은 안내실에 맡겨 주세요.|"
        "실내 빙상장 안전 울타리의 높이 기준을 다음과 같이 개정합니다.|"
        "두 사람이 한 팀으로 트랙을 네 바퀴 돕니다. 한 분이 두 사람 몫을 신청해 주세요.|"
        "마지막 주자가 결승선을 통과한 순서입니다.|생강을 얇게 썰어 물에 끓인 다음 불을 끄고 꿀을 풉니다.|"
        "반별 훈련 영상을 바로 볼 수 있는지 확인하세요."),
    ("final", "en"): (
        "The weaving hall has revised its rules for independent study after a trial run this winter.|"
        "Check the board for changes to your loom assignment.|Tuition covers a full term and a personal set of tools.|"
        "Choose a floor loom by weaving width. Each model comes with a bench.|"
        "I can reach the back treadles without sliding forward on the bench.|"
        "Help new weavers wind a warp and thread their first loom.|"
        "Morning classes meet in the dye room before moving upstairs.|"
        "Turn a sketch into a threading chart you can print at the loom.|"
        "Has anyone got a spare boat shuttle? The swap desk can put us in touch.|"
        "The revised wastewater limits apply to dye houses of all sizes.|"
        "Bring a worn shirt and weave a patch to match the fabric.|"
        "We asked the guild which weave they would use for a set of kitchen towels.|"
        "Whisk the flour into cold water and simmer until smooth. Brush a thin coat onto the warp.|"
        "Check which pattern files are ready to download from the library."),
    ("final", "ja"): (
        "焙煎所の見学通路が完成し、試飲室の利用ルールも変わりました。|"
        "銘柄ごとに次回の焙煎日をお知らせします。|生豆一キロをお好みの深さに煎る料金です。豆代は別途かかります。|"
        "季節のブレンドを二百グラムずつ袋詰めしてお届けします。|"
        "少し冷めると、りんごのような甘みが出てきました。|開店前に豆を選別し、注文ごとに袋に詰める仕事です。|"
        "見学したい銘柄を選び、焙煎が始まる十分前までにお越しください。|豆の温度をグラフに記録してみましょう。|"
        "手回しミルの刃を交換してくれるお店をご存じですか。情報は編集部までお願いします。|"
        "容器に焙煎日を表示する際の基準を改めます。|同じ産地の豆を浅煎りと深煎りで飲み比べます。|"
        "先月、量り売りでよく売れた順にご紹介します。|細かく挽いた豆に少しずつお湯を注ぎ、氷の上に直接落とします。|"
        "銘柄別に定期便の出荷状況をお伝えします。"),
    ("fresh", "ko"): (
        "강변 자전거길에 조명 설치가 끝나 다음 주부터 밤에도 달릴 수 있다. 대여소 운영 방침도 나왔다.|"
        "헬멧을 찾아가실 분은 대여소별 보관함 번호를 확인해 주세요.|"
        "일반 자전거 한 대를 한 시간 빌리는 요금입니다. 헬멧은 무료로 빌려 드립니다.|"
        "시승 행사에서 들어 본 벨 소리를 기억하시나요? 대여소 이름으로 같은 벨을 주문할 수 있어요.|"
        "장갑을 낀 채로도 레버가 잘 눌리고 소리가 멀리까지 퍼져요.|"
        "아침마다 대여소를 돌며 바퀴에 바람을 넣고 낡은 부품을 교체할 분을 찾습니다.|"
        "주말에 각 대여소에서 공원 입구로 가는 첫차 시각입니다. 자전거도 실을 수 있습니다.|"
        "달린 길을 파일로 저장해 다른 지도 앱에서 열어 보세요.|"
        "앞바구니에 줄무늬 가방을 놓고 내렸어요. 보신 분은 센터로 연락 부탁드려요.|"
        "공공 자전거의 제동 장치 점검 주기와 정비 기록 보관 기간을 다음과 같이 개정합니다.|"
        "아이와 함께 강변을 한 바퀴 도는 행사입니다. 가족 대표 한 분이 신청해 주세요.|"
        "지난달 자전거를 가장 많이 빌려 간 대여소부터 소개합니다.|"
        "오트밀에 으깬 바나나를 섞어 얇게 구워요. 식으면 한입 크기로 잘라 두세요.|"
        "출발하기 전에 가까운 대여소에서 자전거를 빌릴 수 있는지 확인하세요."),
    ("fresh", "en"): (
        "The photo lab will stay open until midnight on Fridays. A new rule covers the hours after staff leave.|"
        "Look up your print room to find the locker holding your negatives.|"
        "The annual rate includes installation and two visits from a technician.|"
        "Each scanner is named after the room where you can try it out. Film holders are included.|"
        "I scanned a whole roll without having to adjust the focus between frames.|"
        "Help photographers make test strips and prepare prints for the gallery.|"
        "The van collects film at each print room before heading back to the lab.|"
        "Pick a roll in the catalog and print a single sheet of thumbnails.|"
        "Does anyone have a short lens I can borrow for the night walk? Please call the swap desk.|"
        "The new collection rules cover spent fixer from both home and commercial darkrooms.|"
        "Bring a tripod for a walk along the canal. We will practice long exposures at dusk.|"
        "Readers voted for their favorite sets of prints from the spring show.|"
        "Fold the oats into the dough and bake until the edges turn golden. Cool before packing.|"
        "Check which rooms are taking print orders before uploading your files."),
    ("fresh", "ja"): (
        "水族館は来月から土曜日の閉館時間を延長します。再入館の扱いも決まりました。|"
        "展示室ごとに、給餌の様子を見学できる水槽の番号をお知らせします。|"
        "大人一人分の料金です。初回の入館日から一年間ご利用いただけます。|"
        "飼育員が監修した手のひらサイズのぬいぐるみです。お気に入りの一匹を選んでください。|"
        "おなかに貝を抱えた姿がかわいくて、枕元に飾っています。|"
        "開館前に水槽のガラスを磨き、ろ過装置を点検する仕事です。|"
        "最寄り駅から水族館までの直通バスです。車体の絵柄が便の目印です。|"
        "画面の右下にあるボタンで、水面と水中の映像を切り替えられます。|"
        "大水槽の前で青い帽子を落としました。見かけた方は係までお知らせください。|"
        "展示用水槽の水質検査の頻度と記録の保存期間を次のとおり改めます。|"
        "親子で調餌室を見学し、魚の種類に合わせた餌の切り方を教わります。|"
        "来館者の皆さんに、もう一度会いたい生き物を選んでいただきました。|"
        "バターと砂糖を混ぜ、薄力粉を加えます。生地を魚の形に抜いて焼きましょう。|"
        "ご自宅から今すぐご覧いただける水槽をご案内します。"),
    ("last", "ko"): (
        "도서관이 다음 달부터 평일 밤 열 시까지 문을 연다. 야간 출입 절차도 정했다.|"
        "예약한 책이 도착하면 아래 표에서 이동 도서관 차량별 수령 번호를 확인해 주세요.|"
        "한 달 동안 보관함 한 칸을 쓰는 요금입니다. 열쇠 보증금은 반납할 때 돌려드립니다.|"
        "이동 도서관 옆면에 그려진 삽화를 얇은 금속 책갈피에 새겼습니다.|"
        "모서리가 둥글어서 얇은 책장에 끼워도 자국이 거의 남지 않아요.|"
        "반납 도서를 정리하고 저녁 시간에 무인 대출기 사용을 도와주실 분을 찾습니다.|"
        "매주 수요일 본관 차고지에서 첫 정류장으로 출발하는 시간입니다.|"
        "내 서재에서 읽은 책을 선택하면 제목과 지은이를 한꺼번에 저장할 수 있습니다.|"
        "어제 반납한 그림책에 손편지를 두고 왔어요. 발견하시면 안내 데스크에 연락 부탁드려요.|"
        "이동 도서관의 정차 구역과 보행자 안전거리 기준을 다음과 같이 정합니다.|"
        "아이와 함께 짧은 동화를 쓰고 실로 꿰매어 한 권의 책으로 완성합니다.|"
        "지난달 이동 도서관에서 가장 많은 책을 빌려준 차량을 차례로 소개합니다.|"
        "도서관 카페에서 내는 단호박 수프입니다. 찐 단호박에 두유를 붓고 곱게 갈아 끓이세요.|"
        "차량에서 대출한 책을 스마트폰으로 연장할 수 있는지 확인하세요."),
    ("last", "en"): (
        "The railway museum has revised its platform rules ahead of the first steam run of the season.|"
        "Look up your locomotive to find the number of the latest workshop order.|"
        "The daily rate covers the engine, a crew and two carriages for up to six return trips.|"
        "Our engineers build these ride-on engines to order. Each one comes with a driving trolley.|"
        "The little engine pulled two adults up the steepest part of our garden track without slipping.|"
        "Join the weekend crew to check tickets and help visitors board the train.|"
        "The first train of the day leaves the museum platform at the time shown for each engine.|"
        "Choose a locomotive on the map to download a log of its stops along the line.|"
        "Has anyone found a brass whistle by the turntable? Please call the volunteers in the engine shed.|"
        "These rules set out how often operators must inspect the brakes on heritage passenger trains.|"
        "Ride in the cab with a driver and learn to read the signals on the branch line.|"
        "Visitors chose the three engines they most wanted to see back in steam.|"
        "For the dining car’s lemon biscuits, rub the zest into the sugar before beating in the butter.|"
        "Check which engines are running before you leave for the station."),
    ("last", "ja"): (
        "パン工房は来月から、焼きたての食パンの受け渡し方法を変更します。|"
        "ご注文のセットごとに、お渡しできる整理券の番号をお知らせします。|"
        "月に一度、季節のパンを冷凍便でお届けします。送料は代金に含まれています。|"
        "工房自慢のパンを詰め合わせました。贈り物には手書きのカードをお付けします。|"
        "軽く焼き直すと小麦の香りがふわっと広がります。くるみパンが家族に好評でした。|"
        "朝の仕込みと、焼き上がったパンを店頭に並べる作業をお願いします。|"
        "セットに入る最後のパンが窯から出る時刻です。冷めてから箱に詰めます。|"
        "注文一覧から受取日を選ぶと、その日に必要な材料をまとめて確認できます。|"
        "日曜のパン教室で、しま柄のエプロンを忘れました。見つけた方は受付までご連絡ください。|"
        "包装して販売するパンのアレルギー表示について、文字の大きさを次のとおり定めます。|"
        "親子で生地をこねて、好きな動物の形に仕上げましょう。焼いたパンはお持ち帰りいただけます。|"
        "先月、贈り物に選ばれたパンの詰め合わせを注文数の多い順にご紹介します。|"
        "食パンの耳を細く切り、溶かしたバターを絡めて、低温のオーブンでカリッと焼きます。|"
        "本日発送する詰め合わせの準備状況をこちらでご確認いただけます。"),
}

LEADS = {key: dict(zip(PAGES, text.split("|"), strict=True)) for key, text in LEADS.items()}


@dataclass(frozen=True)
class Copy:
    url: str
    markdown: str
    title: str
    taken_at: float
    state: str = "ok"
    data: object = None


@dataclass(frozen=True)
class Pair:
    id: str
    previous: Copy | None
    current: Copy
    history: tuple[Copy, ...]
    status: str
    must_show: tuple[str, ...]
    noise: tuple[str, ...]
    kind: str
    again: Copy | None = None


def table(w, rows):
    return "\n".join([f"| {w.entry} | {w.detail} |", "| --- | --- |", *rows])


def offers(w, number, swapped):
    prices = [number, number + 10]
    return list(zip(w.items[:2], reversed(prices) if swapped else prices))


def entry(url, n):
    """Another entry of the same site: the address of the page with another number."""
    return f"{url.rpartition('/')[0]}/{10000 + (int(url.rpartition('/')[2]) + 7919 * (n + 1)) % 90000}"


def fact(page, w, lang, url, number, revision, new, noisy_views, again=False, listed=False):
    """Return a block, its meaningful fragments and the type of edit. Revisions before 0 are history."""
    value = number + int(new)
    one, two, three = w.items[:3]
    if listed:
        # A document joins the files beside a text, at the top or at the end.
        files = [f"- [{item}](https://files.example/{lang}/{number + n}.pdf)" for n, item in enumerate((one, two, three))]
        shown = files[:2] if not new else files if number % 2 else [files[2], *files[:2]]
        return "\n".join([f"### {w.section}", "", *shown]), (files[2],), "listed" if new else "unlisted"
    money = {"ko": "₩", "ja": "¥", "en": "$"}[lang]

    def line(kind, text, marker=None):
        return text, (marker or text,), kind

    if page == "news":
        return line("negation", w.no if new else w.yes)
    if page == "board":
        row = f"| {two} | {w.updated} {number} |"
        rows = [f"| {one} | {number - 2} |", f"| {three} | {number - 1} |"]
        if new:
            rows.insert(1, row)
        return table(w, rows), (row,), "row_added" if new else "row_removed"
    if page == "price":
        amount = value + min(0, revision)
        return line("price", f"**{w.price}** {money}{amount:,}", f"{money}{amount:,}")
    if page == "shop":
        rows = tuple(f"| {item} | {money}{price:,} |" for item, price in offers(w, number, new))
        return table(w, rows), rows, "swap"
    if page == "product":
        score = f"4.{2 + new}/5"
        return line("rating", f"> **{one}** · {w.rating} {score}", score)
    if page in {"job", "ministry"}:
        day = 4 + int(new)
        date = {"ko": f"3월 {day}일", "ja": f"3月{day}日", "en": f"March {day}"}[lang]
        if page == "job":
            lead = w.views.format(n=f"{1204 + revision * 107 + again:,}") + " · " if noisy_views else ""
            return line("mixed_deadline" if lead else "deadline", f"{lead}{w.deadline} {date}", date)
        return line("date", f"{w.effective} 2028-04-0{day}", f"2028-04-0{day}")
    if page == "timetable":
        clock = f"09:3{int(new)}"
        return line("time", table(w, [f"| {one} | {w.departure} {clock} |", f"| {two} | 10:20 |"]), clock)
    if page == "docs":
        link = f"{url}/help?chapter={value}"
        return line("link", f"[{w.manual}]({link})", f"chapter={value}")
    if page == "forum":
        fake = f"000-0000-000{int(new)}"
        return line("phone_digit", f"{w.phone} {fake}", fake)
    if page == "event":
        return line("registration", f"**{w.closed if new else w.open}**")
    if page == "ranking":
        first, second = (two, one) if new else (one, two)
        marks = (f"1. {first}", f"2. {second}")
        return "\n".join((f"### {w.chart}", *marks, f"3. {three}")), marks, "rank"
    if page == "recipe":
        return line("quantity", f"- {w.quantity} {value % 80 + 5} g", f"{value % 80 + 5} g")
    assert page == "status"
    return line("state", f"- {one} — {w.down if new else w.up}")


def decorations(w, split, url, number, rev, kinds, inline, again=False):
    """Produce independent, labelled page furniture. Negative revisions go back one day each.

    `again` is the same page a few seconds later. A site renews its clock, tokens, picture hosts and advertisement
    with every request, and our own visit has been counted. All else keeps for a day.
    """
    blocks = []
    served = rev + again
    for key in kinds:
        if key == "space":
            space = " " if rev % 2 else "   "
            blocks.append(f"{w.entry}{space}·{space}{w.items[3]}")
        elif key == "unicode":
            blocks.append(unicodedata.normalize("NFD" if rev % 2 else "NFC", w.accent))
        elif key == "quotes":
            blocks.append(f'"{w.items[4]}"' if rev % 2 else f"“{w.items[4]}”")
        elif key == "relative":
            blocks.append(w.relative.format(n=5 + rev))
        elif key == "clock":
            blocks.append(w.clock.format(n=f"14:{21 + rev:02}:{17 + 5 * again}"))
        elif key == "today":
            blocks.append(w.today.format(n=f"2028-03-{13 + rev:02}"))
        elif key in {"views", "likes", "visitors", "comments"}:
            if key != "views" or not inline:
                seen = again if key in {"views", "visitors"} else 0
                blocks.append(getattr(w, key).format(n=f"{number + 29 * rev + seen:,}"))
        elif key in {"token", "tracking"}:
            name = getattr(w, key)
            value = number + (served if key == "token" else rev)
            blocks.append(f"[{w.next}]({url}/details?id={number}&{name}=d{value:x}bc)")
        elif key == "image":
            blocks.append(f"![{w.picture}](https://img{served + 4}.{split}.test/{number}.jpg)")
        elif key == "recommendations":
            items = [f"- [{item}]({entry(url, i)})" for i, item in enumerate(w.items[3:6])]
            first = (served if number % 2 else rev) % 3  # half of the sites shuffle them for every request
            blocks.append("\n".join([f"### {w.recommendations}", *items[first:], *items[:first]]))
        elif key in {"ad", "teaser"}:
            turn = served if key == "ad" else rev
            banner = w.banner1 if turn % 2 else w.banner2
            target = f"https://{split}-ads.test/click/{turn + 4}" if key == "ad" else entry(url, turn + 4)
            blocks.append(f"**{getattr(w, key)}**\n\n[{banner}]({target})")
        elif key == "moved":
            # Move two entire paragraphs without changing their internal order or text.
            paragraphs = [f"{w.items[6]} — {w.intro}", f"{w.items[7]} — {w.note}"]
            blocks.extend(paragraphs[::-1] if rev % 2 else paragraphs)
        else:
            raise ValueError(key)
    return blocks


def section(w, url, n):
    links = [f"- [{item} {n * 8 + i}]({url}/archive/{n}/{i})" for i, item in enumerate(w.items)]
    return "\n".join([f"## {w.section} {n + 1}", "", *links])


def generate(split="dev", seed=SEED):
    """Yield 200 noisy controls and 200 positives, balanced across the subjects and languages."""
    words = WORDS[split]
    rng = random.Random(f"{seed}/{split}")
    styles = random.Random(f"{seed}/{split}/captions")
    pools = {}

    def draw(lang, key, choices):
        # Sample without replacement so even infrequent widgets display all five variants.
        remaining = pools.setdefault((lang, key), [])
        if not remaining:
            remaining.extend(choices)
            styles.shuffle(remaining)
        return remaining.pop()

    paths = iter(rng.sample(range(10000, 99999), 400))
    for changed in (False, True):
        for i in range(200):
            page = PAGES[i % len(PAGES)]
            lang = ("ko", "en", "ja")[i // len(PAGES) % 3]
            cycle = i // (len(PAGES) * 3)
            long = (cycle + i) % 2 == 1
            label = f"{split}-{lang}-{page}-{'long' if long else 'short'}-{changed * 200 + i:03}"
            url = f"https://{split}.test/{lang}/{page}/{next(paths)}"
            number = rng.randrange(2300, 8900)
            noise = [NOISE[i % len(NOISE)]]
            noise.extend(rng.sample([x for x in NOISE if x not in noise], rng.randrange(4)))
            status = "same"
            if changed:
                status = "changed"
                if i >= 192:
                    status = "new" if i % 2 else "removed"
                if status != "changed" or cycle == 0:
                    noise = []
            if page == "job" and cycle > 0 and "views" not in noise:
                noise.append("views")
            # Pick once per page, including the keys used by its detail links.
            vocab = words[lang]
            labels = {key: draw(lang, key, vocab.captions[key]) for key in noise if key in vocab.captions}
            links = tuple(key for key in ("token", "tracking") if key in noise)
            if links:
                labels["next"] = draw(lang, "next", vocab.captions["next"])
                labels["token"], labels["tracking"] = draw(lang, links, QUERY_KEYS[split])
            w = SimpleNamespace(**vars(vocab), **labels)
            reverse = (cycle + i) % 3 == 1
            listed = changed and page in {"docs", "ministry", "event"} and cycle % 2 == 1
            title = w.titles[page]
            sections = [section(w, url, n) for n in range(16)] if long else []
            position = rng.randrange(len(sections) + 1)

            def snapshot(rev, again=False):
                new = (changed and rev > 0) ^ reverse
                body, markers, kind = fact(page, w, lang, url, number, rev, new, "views" in noise, again, listed)
                widgets = decorations(w, split, url, number, rev, noise, page == "job", again)
                parts = [f"# {title}", *widgets[:1], LEADS[split, lang][page], *sections[:position],
                         body, *sections[position:], w.note, *widgets[1:]]
                data = None
                if page == "shop":
                    items = [{"name": name, "price": cost} for name, cost in offers(w, number, new)]
                    data = {"items": items[::-1] if rev % 2 else items}
                copy = Copy(url, "\n\n".join(parts), title, 1836518400.0 + rev * 86400 + 5 * again, data=data)
                return copy, markers, kind

            previous = snapshot(0)[0] if status != "new" else None
            current, markers, kind = snapshot(1)
            again = snapshot(1, again=True)[0]
            if status == "removed":
                current = again = Copy(url, "", "", current.taken_at, "gone")
            if status != "changed":
                kind, markers = status, ()
            history = ()
            if previous and (i % 3 or page == "price" or {"ad", "teaser"}.intersection(noise)):
                history = tuple(snapshot(-n)[0] for n in range(1, 4))
            if page == "shop" and status in {"changed", "same"}:
                noise.append("data_order")
            yield Pair(label, previous, current, history, status, markers, tuple(noise), kind, again)


def measure(compare, split="dev", seed=SEED, *, copy_type=Copy, verbose=True):
    """A miss or false alarm is a binary decision. Report status and diff quality independently."""
    totals = Counter(missed=0, false=0, wrong_status=0, missing_detail=0, errors=0)
    by_kind = {}
    worst = []

    def materialize(sample):
        return sample if sample is None or copy_type is Copy else copy_type(**asdict(sample))

    for pair in generate(split, seed):
        real = pair.status != "same"
        totals["positive" if real else "negative"] += 1
        issues = []
        try:
            result = compare(materialize(pair.previous), materialize(pair.current), again=materialize(pair.again),
                             history=tuple(materialize(p) for p in pair.history))
            status, text = result.status, result.text
            if status not in {"same", "changed", "new", "removed"} or not isinstance(text, str):
                raise ValueError("invalid comparison result")
        except Exception as exc:
            status, text = type(exc).__name__, ""
            issues.append("errors")
        detected = not issues and status != "same"
        if real and not detected:
            issues.append("missed")
        if not real and detected:
            issues.append("false")
        if status != pair.status:
            issues.append("wrong_status")
        missing = [part for part in pair.must_show if part not in text]
        if detected and missing:
            issues.append("missing_detail")
        totals.update(issues)
        for kind in (pair.kind, *("noise/" + key for key in pair.noise)):
            counts = by_kind.setdefault(kind, Counter())
            counts.update(["pairs", *issues])
        if issues:
            severity = 4 * ("errors" in issues) + 3 * ("missed" in issues) + 2 * ("false" in issues) + len(issues)
            worst.append((severity, f"{pair.id} {pair.kind} {pair.status}->{status} {','.join(issues)} "
                                    f"noise={','.join(pair.noise)} missing={missing!r}"))

    failed = totals["errors"] > 0 or totals["missed"] > 0 or totals["false"] > totals["negative"] * 0.02
    report = dict(split=split, seed=seed, **totals, by_kind=by_kind, failed=failed,
                  worst=[line for _, line in sorted(worst, reverse=True)[:10]])
    if verbose:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def self_check(split, seed):
    def lines(old, new, *, history, again):
        if old is None or new.state == "gone":
            status = "new" if old is None else "removed"
        else:
            status = "changed" if old.markdown.splitlines() != new.markdown.splitlines() else "same"
        return SimpleNamespace(status=status, text=new.markdown + ("\n" + old.markdown if old else ""))

    def nothing(old, new, *, history, again):
        return SimpleNamespace(status="same", text="")

    naive = measure(lines, split, seed, verbose=False)
    blind = measure(nothing, split, seed, verbose=False)
    print(f"{split} seed={seed} lines missed={naive['missed']}/200 false={naive['false']}/200 "
          f"nothing missed={blind['missed']}/200 false={blind['false']}/200")
    return (naive["positive"] == naive["negative"] == 200 and naive["missed"] == naive["missing_detail"] == 0
            and naive["false"] >= 198 and blind["missed"] == 200 and blind["false"] == 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--split", choices=(*WORDS, "both"), default="dev")
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args()
    splits = ("dev", "hold") if args.split == "both" else (args.split,)
    if args.self_check:
        return int(not all([self_check(split, args.seed) for split in splits]))
    from local_crawler.page_changes import PageCopy, compare

    reports = [measure(compare, split, args.seed, copy_type=PageCopy) for split in splits]
    return int(any(report["failed"] for report in reports))


if __name__ == "__main__":
    sys.exit(main())
