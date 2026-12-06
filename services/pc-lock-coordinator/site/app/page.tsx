export default function Home() {
  return (
    <main className="mx-auto max-w-2xl px-6 py-16 text-base leading-7 text-slate-900">
      <p className="font-medium text-blue-700">로컬 연구 크롤러</p>
      <h1 className="mt-3 text-3xl font-semibold">컴퓨터 실행 조정 서비스</h1>
      <p className="mt-6">설치한 크롤러 앱이 실행 권한을 확인하는 비공개 서비스입니다.</p>
      <p className="mt-4">자료와 보관함은 각 컴퓨터에 남습니다. 사용하려면 그 컴퓨터의 크롤러 앱 아이콘을 열어 주세요.</p>
      <p className="mt-4">다른 컴퓨터가 사용 중이면 그 앱을 정상 종료한 뒤 전환합니다. 연결이 끊겼다는 이유만으로 사용 중인 권한을 넘기지 않습니다.</p>
    </main>
  );
}
